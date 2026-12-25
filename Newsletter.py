"""Main entry point: pull data -> style it -> build the PDF newsletter -> (optionally) e-mail it.

Run:  python Newsletter.py            (build only, unless config.SEND_EMAIL = True)
      python Newsletter.py --send     (build and send)
Each section is isolated: if one data source fails, it is logged and skipped.
"""

import argparse
import os
import re
import smtplib
import warnings
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from reportlab.lib.units import inch
from reportlab.platypus import (
    CondPageBreak,
    KeepTogether,
    PageBreak,
    SimpleDocTemplate,
    Spacer,
)

import config as cfg
import data_loading as dl
import news_rss_feed_client as feeds
import styling as st
from data_loading import MissingApiKey, load_env_file
from util import (
    build_email_message,
    create_sub_folders,
    email_subject,
    filter_deliverable_bonds,
    get_report_window,
    logger,
    prepare_futures_plot_data,
    setup_logging,
    truncate,
)

# Data loaders: standalone classes, configured from config.py (see data_loading.py / README)
MARKET = dl.MarketDataLoader.from_config(cfg)
MACRO = dl.MacroDataLoader.from_config(cfg)
POWER = dl.PowerDataLoader.from_config(cfg, market=MARKET)
FUNDAMENTALS = dl.EnergyFundamentalsLoader.from_config(cfg)
NEWS = feeds.NewsFeedClient.from_config(cfg)
WEATHER = dl.WeatherDataLoader.from_config(cfg)
# API-key loaders: need keys in the environment / .env (see .env.example); their sections are skipped until then
GAS = dl.GasStorageLoader.from_config(cfg)
ENTSOE = dl.EntsoeLoader.from_config(cfg)
EQ = dl.EnergyQuantifiedLoader.from_config(cfg)
REBASE = dl.RebaseEnergyLoader.from_config(cfg)
TANKERKOENIG = dl.TankerkoenigLoader.from_config(cfg)
INFRANODE_FUEL = dl.InfraNodeFuelLoader.from_config(cfg)
EU_FUEL_HISTORY = dl.EuropeanCommissionFuelHistoryLoader.from_config(cfg)
RAM = dl.RamPriceLoader.from_config(cfg)

Window = Dict[str, Any]  # output of util.get_report_window

warnings.filterwarnings("ignore", category=UserWarning, module="FinNews")


def _chart_or_note(fig: go.Figure, filename: str, height: int = 0) -> List:
    """Export the figure and return it as a PDF image, or a short note if export failed.

    Args:
        fig (go.Figure): Value used to control or describe fig for this operation.
        filename (str): Value used to control or describe filename for this operation.
        height (int, optional): Value used to control or describe height for this operation. Defaults to 0.

    Returns:
        List: List of output flowables or records described above.
    """
    img = st.chart_image(st.save_figure(fig, filename, height or None))
    return (
        [img]
        if img
        else [st.note("Chart could not be rendered (is kaleido installed?).")]
    )


# ----------------------------------------------------------------------------
# ENERGY sections
# ----------------------------------------------------------------------------
def _trading_takeaways() -> List[str]:
    """Auto-generated trading observations from the analytics loaders; each one is skipped on failure.

    Args:
        None: No caller-supplied arguments.

    Returns:
        List[str]: List of output flowables or records described above.
    """
    out: List[str] = []

    def add(fn: Callable[[], str]) -> None:
        """Run one takeaway builder, ignoring failures.

        Args:
            fn (Callable[[], str]): Value used to control or describe fn for this operation.

        Returns:
            None: None. Performs the documented operation without returning a value.
        """
        try:
            out.append(fn())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Takeaway skipped: %s", exc)

    def storage() -> str:
        """US crude and gas storage vs 5-year average.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        eia = FUNDAMENTALS.get_eia_summary().set_index("Series")
        parts = [
            f"{k.replace('US ', '')} {eia.loc[k, 'vs 5y avg %']:+.1f}%"
            for k in cfg.EIA_BAND_SERIES
            if k in eia.index
        ]
        reads = []
        crude_dev = eia.loc["US Crude Stocks ex SPR", "vs 5y avg %"] if "US Crude Stocks ex SPR" in eia.index else np.nan
        gas_dev = eia.loc["US Natural Gas Storage (L48)", "vs 5y avg %"] if "US Natural Gas Storage (L48)" in eia.index else np.nan
        if pd.notna(crude_dev):
            reads.append(
                "tight US crude stocks support crude longs"
                if crude_dev < -2
                else "ample US crude stocks weigh on crude"
                if crude_dev > 2
                else "US crude stocks near their 5-year norm, no storage edge in oil"
            )
        if pd.notna(gas_dev):
            reads.append(
                "low US gas stocks support Henry Hub longs"
                if gas_dev < -2
                else "ample US gas stocks weigh on Henry Hub"
                if gas_dev > 2
                else "US gas stocks near their 5-year norm, no storage edge in gas"
            )
        takeaway = "<b>US stocks vs 5y average:</b> " + ", ".join(parts) + "."
        result = takeaway + (" <b>Read:</b> " + "; ".join(reads) + "." if reads else "")
        try:
            calendar = MACRO.get_economic_calendar(
                start_date=pd.Timestamp.now().normalize() - pd.Timedelta(days=7), coming_days=8
            )
            surprises = FUNDAMENTALS.get_eia_surprises(
                FUNDAMENTALS.get_eia_summary(), calendar
            ).set_index("Series")
            if "US Crude Stocks ex SPR" in surprises.index:
                surprise = float(surprises.loc["US Crude Stocks ex SPR", "Surprise"])
                result += (
                    f" Latest EIA crude surprise {surprise:+.1f} mb vs consensus"
                    f" ({'looser than expected, bearish crude' if surprise > 0 else 'tighter than expected, bullish crude'})."
                )
        except Exception as exc:  # noqa: BLE001 - surprise context is optional
            logger.info("Storage surprise context skipped: %s", exc)
        return result

    def curves() -> str:
        """Curve shape of WTI and Henry Hub.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        cs = {
            l: MARKET.get_commodity_futures_curve(r, l)
            for l, r in cfg.COMMODITY_FUTURES.items()
        }
        t = MARKET.get_curve_structure(cs)
        reads = {"Backwardation": "long bias", "Contango": "short bias", "Flat": "no curve edge"}
        return (
            "<b>Curve shape (M12 vs front):</b> "
            + ", ".join(
                f"{r['Market'].split(' (')[0]} {r['Shape (M12)'].lower()} ({r['M12 vs front %']:+.1f}%, {reads.get(r['Shape (M12)'], 'no curve edge')})"
                for _, r in t.iterrows()
            )
            + "."
        )

    def positioning() -> str:
        """Managed money percentile extremes.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        p = FUNDAMENTALS.get_positioning_summary(FUNDAMENTALS.get_cftc_positioning())
        crowded_long = p[p["3y percentile"] >= 90]
        crowded_short = p[p["3y percentile"] <= 10]
        parts = []
        if not crowded_long.empty:
            parts.append(
                "crowded long: "
                + ", ".join(f"{r['Market']} ({r['3y percentile']:.0f}th pct)" for _, r in crowded_long.iterrows())
                + " — squeeze risk caps long conviction"
            )
        if not crowded_short.empty:
            parts.append(
                "crowded short: "
                + ", ".join(f"{r['Market']} ({r['3y percentile']:.0f}th pct)" for _, r in crowded_short.iterrows())
                + " — squeeze risk supports bounces against shorts"
            )
        if not parts:
            return "<b>Positioning:</b> no CFTC extremes (no market beyond the 10th/90th 3-year percentile) — no positioning edge."
        return "<b>Positioning:</b> " + "; ".join(parts) + "."

    def spark() -> str:
        """Clean spark spread 7d vs 30d.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        c = POWER.get_clean_spark_spread()["Clean spark spread"].dropna()
        week, month = c.tail(7).mean(), c.tail(30).mean()
        read = (
            "widening versus the 30-day average supports German power margins"
            if week > month
            else "compressing versus the 30-day average pressures gas-fired margins"
        )
        return f"<b>Clean spark spread:</b> 7-day average {week:,.0f} vs 30-day {month:,.0f} EUR/MWh — {read}."

    def negatives() -> str:
        """Negative-price hours in the last 30 days.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        pf = POWER.get_power_fundamentals()
        w = pf[pf["Time"] > pf["Time"].max() - pd.Timedelta(days=30)]
        negative_hours = int((w["Price"] < 0).sum())
        read = (
            "frequent negative prices signal solar oversupply — midday power bias bearish"
            if negative_hours > 20
            else "occasional negative prices signal midday oversupply"
            if negative_hours > 0
            else "no oversupply signal"
        )
        return f"<b>German day-ahead:</b> {negative_hours} negative-price hours in the last 30 days — {read}."

    def vol() -> str:
        """Instrument with the highest volatility percentile.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        r = (
            MARKET.get_market_risk_table(cfg.ENERGY_FUTURES)
            .sort_values("Vol pctl")
            .iloc[-1]
        )
        read = (
            "elevated volatility argues for smaller energy position sizes"
            if r["Vol pctl"] >= 80
            else "compressed volatility leaves room for size, but breakout risk rises"
            if r["Vol pctl"] <= 20
            else "volatility is mid-range, no sizing signal"
        )
        return f"<b>Volatility:</b> {r['Instrument']} is at the {r['Vol pctl']:.0f}th percentile of its 2-year realised-vol range ({r[f'{cfg.VOL_WINDOW}d Vol %']:.0f}%) — {read}."

    def rates_credit() -> str:
        """Summarise the current US curve and weekly high-yield credit move.

        Args:
            None: No caller-supplied arguments.

        Returns:
            str: Text result described above.
        """
        curves = MACRO.get_curve_formations()
        us_2s10s = curves[
            (curves["Country"] == "United States") & (curves["Spread"] == "2s10s")
        ]
        credit = MACRO.get_credit_spreads()
        high_yield = credit[credit["Index"].str.contains("high yield", case=False)]
        parts = []
        if not us_2s10s.empty:
            row = us_2s10s.iloc[0]
            parts.append(
                f"US 2s10s {row['Basis Points']:+.0f} bp ({row['Curve Formation'].lower()})"
            )
        if not high_yield.empty:
            row = high_yield.iloc[0]
            parts.append(
                f"{row['Index']} OAS {row['OAS (bp)']:.0f} bp, 1W {row['1W (bp)']:+.0f} bp"
            )
        if not high_yield.empty:
            weekly = float(high_yield.iloc[0]["1W (bp)"])
            if weekly > 10:
                parts.append("credit widening is a risk-off headwind for energy longs")
            elif weekly < -10:
                parts.append("credit tightening supports risk appetite")
        if not parts:
            raise ValueError("No rates or credit indicators available")
        return "<b>Rates & credit:</b> " + "; ".join(parts) + "."

    for fn in (storage, curves, positioning, spark, negatives, vol, rates_credit):
        add(fn)
    return out


def _latest_yahoo_date(ticker: str) -> pd.Timestamp:
    """Latest available Yahoo close date for one ticker (freshness provenance helper).

    Args:
        ticker (str): Yahoo Finance ticker symbol.

    Returns:
        pd.Timestamp: Latest observation date, or NaT when unavailable.
    """
    try:
        hist = MARKET.get_price_history({ticker: ticker}, 10)
        return pd.Timestamp(hist.index[-1]) if not hist.empty and ticker in hist else pd.NaT
    except Exception:  # noqa: BLE001 - provenance is best-effort
        return pd.NaT


def _freshness_rows(win: Window) -> pd.DataFrame:
    """Per-source freshness/status rows for the appendix sign-off table.

    Args:
        win (Window): Report-window dictionary with the issue date.

    Returns:
        pd.DataFrame: Source, Instrument/Series, Latest observation, Status rows.
    """
    rows: List[Dict[str, Any]] = []
    today = pd.Timestamp(win["today"]).normalize()
    for name, ticker in cfg.ENERGY_FUTURES.items():
        latest = _latest_yahoo_date(ticker)
        if pd.isna(latest):
            status = "Proxy/unavailable"
        elif latest >= today - pd.Timedelta(days=4):
            status = "Fresh"
        elif latest >= today - pd.Timedelta(days=10):
            status = "Stale"
        else:
            status = "Old"
        source = "Yahoo Finance proxy" if name in {"TTF Gas (EUR/MWh)", "Carbon ETC (CO2.L)"} else "Yahoo Finance"
        rows.append({"Source": source, "Series": name, "Latest observation": latest, "Status": status})
    try:
        eq_summary = EQ.get_settlement_summary()
        for _, row in eq_summary.iterrows():
            as_of = pd.Timestamp(row["As of"])
            status = "Fresh" if as_of >= today - pd.Timedelta(days=4) else "Stale" if as_of >= today - pd.Timedelta(days=10) else "Old"
            rows.append(
                {"Source": "Energy Quantified settlements", "Series": str(row["Curve"]), "Latest observation": as_of, "Status": status}
            )
    except Exception as exc:  # noqa: BLE001 - EQ is optional in the appendix too
        logger.info("Source-status appendix: EQ settlements unavailable: %s", exc)
    try:
        ram = RAM.get_ram_prices(days=7)
        if not ram.empty:
            latest = pd.Timestamp(ram.index[-1])
            status = "Fresh" if latest >= today - pd.Timedelta(days=4) else "Stale"
            rows.append({"Source": "GeniusTechLab/MemoryIndex", "Series": "RAM prices", "Latest observation": latest, "Status": status})
    except Exception as exc:  # noqa: BLE001
        logger.info("Source-status appendix: RAM prices unavailable: %s", exc)
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame["Latest observation"] = pd.to_datetime(frame["Latest observation"]).dt.strftime("%d %b %Y")
    return frame


def section_source_status(win: Window) -> List:
    """Appendix sign-off: per-source freshness and proxy status for this issue.

    Args:
        win (Window): Report-window dictionary with the issue date.

    Returns:
        List: List of output flowables or records described above.
    """
    frame = _freshness_rows(win)
    if frame.empty:
        return [st.heading("Source Status & Freshness"), st.note("No freshness rows available.")]
    return [
        st.heading(
            "Source Status & Freshness",
            "Appendix sign-off: latest observation per key series (proxy rows are labelled, not hidden)",
        ),
        st.build_table(frame, st.table_style_eurex_events, col_widths=[170, 170, 80, 67]),
        st.note(
            "Fresh = within 4 calendar days of the report date; Stale = within 10 days; Old = older. "
            "TTF/carbon use EQ settlements when the key allows and Yahoo proxies otherwise (see bias section)."
        ),
        st.source_note("Loader-level latest-observation dates; see each section's source note for licensing terms."),
    ]


def section_energy_dashboard(win: Window) -> List:
    """Headline tiles (oil, gas, power, spreads) and an automatic 'key moves' list.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    perf = MARKET.get_performance_table(cfg.ENERGY_FUTURES)
    spreads = MARKET.get_energy_spreads(30)
    da = POWER.get_day_ahead_prices()
    day_avg = da.groupby(da["Time"].dt.normalize())["Price"].mean()
    today_avg = day_avg.get(win["today"])
    next_avg = day_avg.get(win["today"] + pd.Timedelta(days=1))

    def tile(name: str, label: str, decimals: int = 2) -> Dict[str, Any]:
        """KPI tile for one instrument of the performance table.

        Args:
            name (str): Display name or identifier of the object being processed.
            label (str): Display label assigned to the returned series or section.
            decimals (int, optional): Value used to control or describe decimals for this operation. Defaults to 2.

        Returns:
            Dict[str, Any]: Dict[str, Any]: Result described above.
        """
        row = perf.loc[name]
        return {
            "label": label,
            "value": f"{row['Price']:,.{decimals}f}",
            "change": row["1-Day %"],
            "caption": "1D",
        }

    tiles1 = [
        tile("Brent Crude (USD/bbl)", "Brent USD/bbl"),
        tile("WTI Crude (USD/bbl)", "WTI USD/bbl"),
        tile("Henry Hub Gas (USD/MMBtu)", "Henry Hub USD/MMBtu", 3),
        tile("TTF Gas (EUR/MWh)", "TTF EUR/MWh"),
    ]
    tiles2 = [
        {
            "label": "DE day-ahead, today avg EUR/MWh",
            "value": f"{today_avg:,.0f}" if today_avg == today_avg else "n/a",
        },
        {
            "label": "DE day-ahead, tomorrow avg EUR/MWh",
            "value": f"{next_avg:,.0f}" if next_avg is not None else "pending",
            "change": (next_avg / today_avg - 1) * 100
            if next_avg is not None and today_avg
            else None,
            "caption": "vs today",
        },
        {
            "label": "3-2-1 crack USD/bbl",
            "value": f"{spreads.iloc[:, 0].dropna().iloc[-1]:,.1f}",
        },
        {
            "label": "TTF - HH USD/MMBtu",
            "value": f"{spreads.iloc[:, 2].dropna().iloc[-1]:,.1f}",
        },
    ]
    week = perf["7-Day %"].dropna().sort_values()
    winners = [
        f"{name.split(' (', 1)[0]} {value:+.1f}%"
        for name, value in week.tail(3)[::-1].items()
    ]
    losers = [
        f"{name.split(' (', 1)[0]} {value:+.1f}%"
        for name, value in week.head(3).items()
    ]
    lines = [
        f"<b>7-day winners:</b> {', '.join(winners)}.",
        f"<b>7-day losers:</b> {', '.join(losers)}.",
    ]
    if not da.empty:
        t = da[da["Time"].dt.normalize() == da["Time"].dt.normalize().max()]
        lines.append(
            f"<b>Power:</b> latest day-ahead curve ({t['Time'].iloc[0]:%d.%m.}) peaks at "
            f"{t['Price'].max():,.0f} EUR/MWh ({t.loc[t['Price'].idxmax(), 'Time']:%H:%M}) and troughs at "
            f"{t['Price'].min():,.0f} EUR/MWh ({t.loc[t['Price'].idxmin(), 'Time']:%H:%M})."
        )
    return [
        st.heading(
            "Executive Summary & Energy Dashboard",
            f"Prices as of last close, {win['date_label']}",
        ),
        st.kpi_tiles(tiles1),
        Spacer(1, 6),
        st.kpi_tiles(tiles2),
        Spacer(1, 10),
        *st.bullets(lines),
        Spacer(1, 6),
        st.note("<b>Trading takeaways</b>"),
        *st.bullets(_trading_takeaways()),
        st.source_note(
            "Yahoo Finance (futures, 1-day change), Energy-Charts / Fraunhofer ISE (power day-ahead)."
        ),
    ]


def _eq_settlement_rows() -> Tuple[pd.DataFrame, List[str]]:
    """EQ exchange settlements mapped onto the bias-scorecard instruments, if the key works.

    Returns:
        Tuple[pd.DataFrame, List[str]]: (performance-shaped frame indexed by instrument, source notes).
    """
    mapping = {
        "TTF gas": "TTF Gas (EUR/MWh)",
        "EUA carbon": "Carbon ETC (CO2.L)",
    }
    try:
        summary = EQ.get_settlement_summary().set_index("Curve")
    except Exception as exc:  # noqa: BLE001 - no key or no subscribed curve: keep the Yahoo proxies
        logger.info("EQ settlements unavailable for the bias scorecard (%s); using Yahoo proxies", exc)
        return pd.DataFrame(), []
    rows: Dict[str, Dict[str, Any]] = {}
    notes: List[str] = []
    for curve_label, instrument in mapping.items():
        if curve_label not in summary.index:
            continue
        row = summary.loc[curve_label]
        rows[instrument] = {
            "Price": float(row["Latest"]),
            "30-Day %": float(row["30-day %"]) if pd.notna(row["30-day %"]) else np.nan,
            "vs 50d MA %": float(row["vs 50d MA %"]) if pd.notna(row["vs 50d MA %"]) else np.nan,
        }
        notes.append(f"{instrument} from EQ settlements (as of {pd.Timestamp(row['As of']):%d %b %Y})")
    return pd.DataFrame.from_dict(rows, orient="index"), notes


def section_energy_bias(win: Window) -> List:
    """Rule-based directional bias scorecard for the energy futures complex.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    performance = MARKET.get_performance_table(cfg.ENERGY_FUTURES)
    risk = MARKET.get_market_risk_table(cfg.ENERGY_FUTURES)
    eq_rows, eq_notes = _eq_settlement_rows()
    if not eq_rows.empty:
        for instrument, values in eq_rows.iterrows():
            if instrument in performance.index:
                performance.loc[instrument, "Price"] = values["Price"]
                performance.loc[instrument, "30-Day %"] = values["30-Day %"]
            risk = risk.set_index("Instrument")
            if instrument in risk.index:
                risk.loc[instrument, "vs 50d MA %"] = values["vs 50d MA %"]
            risk = risk.reset_index()
    try:
        curve_structure = MARKET.get_curve_structure(
            {label: MARKET.get_commodity_futures_curve(root, label) for label, root in cfg.COMMODITY_FUTURES.items()}
        )
    except Exception as exc:  # noqa: BLE001 - curve sub-score is optional, the scorecard keeps the other signals
        logger.warning("Bias scorecard: future curves unavailable: %s", exc)
        curve_structure = None
    try:
        positioning = FUNDAMENTALS.get_positioning_summary(FUNDAMENTALS.get_cftc_positioning())
    except Exception as exc:  # noqa: BLE001 - positioning sub-score is optional
        logger.warning("Bias scorecard: CFTC positioning unavailable: %s", exc)
        positioning = None
    try:
        storage = FUNDAMENTALS.get_eia_summary().set_index("Series")
    except Exception as exc:  # noqa: BLE001 - storage sub-score is optional
        logger.warning("Bias scorecard: EIA storage unavailable: %s", exc)
        storage = None
    bias = MARKET.get_energy_bias(performance, risk, curve_structure, positioning, storage)
    bias = bias.sort_values(["Score", "Instrument"], ascending=[False, True]).reset_index(drop=True)
    try:
        backtest_stats, _ = MARKET.get_bias_backtest(cfg.ENERGY_FUTURES)
    except Exception as exc:  # noqa: BLE001 - validation context is optional
        logger.info("Bias backtest unavailable: %s", exc)
        backtest_stats = pd.DataFrame()
    shown = (
        bias[["Instrument", "Bias", "Conviction", "Score", "Trend", "Curve", "Fundamental", "Positioning"]]
        .rename(columns={"Fundamental": "Storage", "Positioning": "CFTC pos."})
        .copy()
    )
    shown = _fmt_cols(
        shown,
        {
            "Score": "{:+.0f}",
            "Trend": "{:+.0f}",
            "Curve": "{:+.0f}",
            "Storage": "{:+.0f}",
            "CFTC pos.": "{:+.0f}",
        },
    )
    bullets = []
    longs = bias[bias["Bias"] == "Long"]
    shorts = bias[bias["Bias"] == "Short"]
    if not longs.empty:
        top_score = longs["Score"].max()
        top_rows = longs[longs["Score"] == top_score]
        names = ", ".join(str(name) for name in top_rows["Instrument"])
        conviction = f", {top_rows.iloc[0]['Conviction'].lower()} conviction" if len(top_rows) == 1 else ""
        bullets.append(f"<b>Strongest long bias:</b> {names} (bias score {top_score:+.0f}{conviction}).")
    if not shorts.empty:
        top_score = shorts["Score"].min()
        top_rows = shorts[shorts["Score"] == top_score]
        names = ", ".join(str(name) for name in top_rows["Instrument"])
        conviction = f", {top_rows.iloc[0]['Conviction'].lower()} conviction" if len(top_rows) == 1 else ""
        bullets.append(f"<b>Strongest short bias:</b> {names} (bias score {top_score:+.0f}{conviction}).")
    crowded = bias[bias["Positioning"] == -1.0]
    if not crowded.empty:
        bullets.append(
            "<b>Crowded positioning:</b> "
            + ", ".join(str(name) for name in crowded["Instrument"])
            + " — longs are vulnerable to a squeeze-driven pullback; treat long bias there with reduced size."
        )
    neutral = bias[bias["Bias"] == "Neutral"]
    if not neutral.empty:
        bullets.append(
            "<b>No directional edge:</b> " + ", ".join(str(name) for name in neutral["Instrument"]) + "."
        )
    output: List = [
        st.heading(
            "Directional Bias: Energy Futures",
            "Rule-based long / short / neutral scorecard from trend, curve, storage and positioning",
        ),
        st.build_table(
            shown,
            st.table_style_eurex_events,
            col_widths=[145, 56, 64, 36, 42, 42, 48, 54],
        ),
        *st.bullets(bullets),
    ]
    if not backtest_stats.empty:
        bt = backtest_stats.copy()
        bt_shown = _fmt_cols(
            bt[
                [
                    "Instrument",
                    "Hit rate %",
                    "Avg active %",
                    "Cum. net %",
                    "Max DD %",
                    "Trades",
                    "Fwd 5d hit %",
                    "Fwd 20d hit %",
                ]
            ],
            {
                "Hit rate %": "{:.1f}",
                "Avg active %": "{:+.3f}%",
                "Cum. net %": "{:+.1f}%",
                "Max DD %": "{:.1f}%",
                "Fwd 5d hit %": "{:.1f}",
                "Fwd 20d hit %": "{:.1f}",
            },
        )
        output += [
            Spacer(1, 6),
            st.note(
                "<b>Trend-core validation</b> (walk-forward, prior-close signal, "
                f"{cfg.BIAS_BACKTEST_COST_BPS:g} bps per position change; curve/storage/positioning "
                "sub-scores have no historical reconstruction and are not backtested here)"
            ),
            st.build_table(
                bt_shown,
                st.table_style_eurex_events,
                col_widths=_equal_widths(bt_shown, 120),
            ),
        ]
    return output + [
        st.note(
            "Score = 2x trend (price vs 50-day MA and 30-day momentum must agree) + curve "
            "(backwardation long / contango short; only WTI and Henry Hub have curves here) "
            "+ storage (US stocks vs 5-year average, applied to Brent as a proxy) "
            "+ positioning (CFTC 3-year percentile extremes >=90 / <=10 count against the crowd). "
            "Blank sub-scores mean that input is unavailable for the instrument. "
            + ("; ".join(eq_notes) + ". " if eq_notes else "TTF/carbon rows use Yahoo proxies when EQ settlements are unavailable. ")
            + "Educational signal summary, not financial advice or a trading recommendation."
        ),
        st.source_note("Yahoo Finance (prices and curves), EIA (stocks), CFTC (positioning)" + (", Energy Quantified settlements (TTF/carbon)." if eq_notes else ".")),
    ]


def _library_sessions(market: str, day_start: pd.Timestamp, day_end: pd.Timestamp) -> Optional[List[Tuple[pd.Timestamp, pd.Timestamp]]]:
    """Sessions for one market from a free offline calendar library, or None to use config.

    Holidays, early closes and lunch breaks come from the library; any import or
    calendar failure returns None so the caller falls back to EXCHANGE_HOURS.

    Args:
        market (str): Market label as in EXCHANGE_CALENDAR_SOURCES.
        day_start (pd.Timestamp): Tz-aware start of the report day in home time.
        day_end (pd.Timestamp): Tz-aware end of the report day in home time.

    Returns:
        Optional[List[Tuple[pd.Timestamp, pd.Timestamp]]]: Tz-aware (start, end) sessions, or None.
    """
    source = cfg.EXCHANGE_CALENDAR_SOURCES.get(market)
    if not source:
        return None
    library, calendar_name = source
    home_timezone = str(day_start.tz)
    try:
        if library == "exchange_calendars":
            import exchange_calendars as xcals

            calendar = xcals.get_calendar(calendar_name)
            start_date = (day_start - pd.Timedelta(days=2)).date()
            end_date = (day_end + pd.Timedelta(days=7)).date()
            frame = calendar.schedule.loc[str(start_date):str(end_date)]
            pairs: List[Tuple[pd.Timestamp, pd.Timestamp]] = []
            for _, row in frame.iterrows():
                open_ts, close_ts = pd.Timestamp(row["open"]), pd.Timestamp(row["close"])
                segments = [(open_ts, close_ts)]
                if pd.notna(row.get("break_start")) and pd.notna(row.get("break_end")):
                    segments = [(open_ts, pd.Timestamp(row["break_start"])), (pd.Timestamp(row["break_end"]), close_ts)]
                pairs.extend(segments)
            return [(s.tz_convert(home_timezone), e.tz_convert(home_timezone)) for s, e in pairs]
        if library == "pandas_market_calendars":
            import pandas_market_calendars as mcal

            calendar = mcal.get_calendar(calendar_name)
            frame = calendar.schedule(
                start_date=str((day_start - pd.Timedelta(days=2)).date()),
                end_date=str((day_end + pd.Timedelta(days=7)).date()),
            )
            pairs = []
            for _, row in frame.iterrows():
                open_ts = pd.Timestamp(row["market_open"])
                close_ts = pd.Timestamp(row["market_close"])
                segments = [(open_ts, close_ts)]
                if "night_close" in frame.columns and pd.notna(row.get("night_close")):
                    day_open = pd.Timestamp(row["day_open"]) if pd.notna(row.get("day_open")) else open_ts
                    segments = [(open_ts, pd.Timestamp(row["night_close"])), (day_open, close_ts)]
                if pd.notna(row.get("break_start")) and pd.notna(row.get("break_end")):
                    break_start = pd.Timestamp(row["break_start"])
                    break_end = pd.Timestamp(row["break_end"])
                    split: List[Tuple[pd.Timestamp, pd.Timestamp]] = []
                    for seg_start, seg_end in segments:
                        if seg_start < break_start and seg_end > break_end:
                            split.append((seg_start, break_start))
                            split.append((break_end, seg_end))
                        else:
                            split.append((seg_start, seg_end))
                    segments = split
                pairs.extend(segments)
            return [(s.tz_convert(home_timezone), e.tz_convert(home_timezone)) for s, e in pairs]
    except Exception as exc:  # noqa: BLE001 - any library problem falls back to the config schedule
        logger.warning("Market Hours: calendar '%s' unavailable for %s (%s); using config hours", calendar_name, market, exc)
    return None


def _exchange_sessions(
    day: pd.Timestamp, reference: pd.Timestamp, home_timezone: str
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Today's sessions per market in home time, plus a status table.

    Markets with a library calendar (EXCHANGE_CALENDAR_SOURCES) use its holidays,
    early closes and breaks; the rest (EPEX 24/7, ICE Brent, LME, US overnight)
    use the regular config schedules in EXCHANGE_HOURS, which ignore holidays.

    Args:
        day (pd.Timestamp): Naive home-timezone date of the report day.
        reference (pd.Timestamp): Naive home-timezone generation time for the status column.
        home_timezone (str): IANA timezone all times are displayed in.

    Returns:
        Tuple[pd.DataFrame, pd.DataFrame]: Session bars (Market, Start, End, Label) for the
        strip chart and a summary table (Market, Open, Close, Status, Next).
    """
    home_day = pd.Timestamp(day).normalize()
    day_start = home_day.tz_localize(home_timezone)
    day_end = day_start + pd.Timedelta(days=1)
    generation = pd.Timestamp(reference).tz_localize(home_timezone)
    config_schedules: Dict[str, Tuple[str, Dict[int, List[Tuple[str, str]]]]] = {}
    for timezone, markets in cfg.EXCHANGE_HOURS.items():
        for market, schedule in markets:
            config_schedules[market] = (timezone, schedule)
    for market, fallback in cfg.EXCHANGE_FALLBACK.items():
        config_schedules.setdefault(market, fallback)
    bars: List[Dict[str, Any]] = []
    lookup: Dict[str, List[Tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for market in config_schedules:
        intervals = _library_sessions(market, day_start, day_end)
        if intervals is None:
            timezone, schedule = config_schedules[market]
            intervals = []
            local_today = pd.Timestamp(day).tz_localize(timezone).normalize()
            for offset in (-1, 0, 1):
                local_date = (local_today + pd.Timedelta(days=offset)).normalize()
                for open_text, close_text in schedule.get(local_date.weekday(), []):
                    start = local_date + pd.Timedelta(hours=int(open_text[:2]), minutes=int(open_text[3:]))
                    end = local_date + pd.Timedelta(hours=int(close_text[:2]), minutes=int(close_text[3:]))
                    if end <= start:
                        end += pd.Timedelta(days=1)
                    intervals.append((start.tz_convert(home_timezone), end.tz_convert(home_timezone)))
        intervals = sorted(intervals)
        merged: List[Tuple[pd.Timestamp, pd.Timestamp]] = []
        for start, end in intervals:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        lookup[market] = merged
        for start, end in merged:
            if end > day_start and start < day_end:
                bars.append(
                    {
                        "Market": market,
                        "Start": start.tz_localize(None),
                        "End": end.tz_localize(None),
                        "Label": f"{market}: {start:%H:%M}–{end:%H:%M}",
                    }
                )
    rows: List[Dict[str, Any]] = []
    for market, intervals in lookup.items():
        today_segments = [(s, e) for s, e in intervals if e > day_start and s < day_end]
        current = next(((s, e) for s, e in intervals if s <= generation < e), None)
        if current:
            status = "Open"
            nxt = min((e for _, e in intervals if e > generation), default=None)
            next_text = f"closes {nxt:%H:%M}" if nxt is not None else "—"
        else:
            status = "Closed"
            upcoming = next(((s, e) for s, e in intervals if s > generation), None)
            next_text = (
                f"opens {upcoming[0]:%H:%M}" + ("" if upcoming[0].date() == home_day.date() else f" ({upcoming[0]:%d %b})")
                if upcoming
                else "—"
            )
        if today_segments:
            open_text = f"{min(s for s, _ in today_segments):%H:%M}"
            close_text = f"{max(e for _, e in today_segments):%H:%M}"
        else:
            open_text = close_text = "—"
        rows.append(
            {
                "Market": market,
                "Open": open_text,
                "Close": close_text,
                "Status": status,
                "Next": next_text,
            }
        )
    return pd.DataFrame(bars), pd.DataFrame(rows)


def section_exchange_hours(win: Window) -> List:
    """Today's regular exchange sessions in Berlin time: strip chart, status table, deadlines.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    timezone = cfg.TIMEZONE
    generation = pd.Timestamp.now(tz=timezone).tz_localize(None)
    sessions, summary = _exchange_sessions(win["today"], generation, timezone)
    output: List = [
        st.heading(
            "Market Hours",
            f"Today's sessions ({win['today']:%a %d %b %Y}), all times {timezone}; holidays for library calendars",
        )
    ]
    if sessions.empty:
        output.append(st.note("No regular sessions computed for today (weekend or holiday configuration)."))
        return output
    output.append(
        *_chart_or_note(
            st.session_strip_chart(sessions, now=generation, origin=win["today"]),
            "ExchangeHours.png",
            height=90 + 34 * sessions["Market"].nunique(),
        )
    )
    if not summary.empty:
        output.append(
            st.build_table(
                summary,
                st.table_style_eurex_events,
                col_widths=[185, 62, 62, 62, 116],
            )
        )
    deadlines = [
        f"{clock} — {label}"
        for clock, label in cfg.EXCHANGE_DEADLINES
        if pd.Timestamp(f"{win['today']:%Y-%m-%d} {clock}") > generation
    ]
    if deadlines:
        output.append(st.note("<b>Still ahead today:</b> " + "; ".join(deadlines) + "."))
    output.append(
        st.note(
            "Sessions come from the free offline calendar libraries exchange_calendars and "
            "pandas_market_calendars (holidays, early closes and lunch breaks included) "
            "where available, converted from each exchange's IANA timezone so daylight-saving "
            "shifts are automatic. EPEX intraday (24/7), ICE Brent, LME and the US overnight "
            "session use the regular config schedules in config.py, which ignore holidays."
        )
    )
    output.append(
        st.source_note(
            "exchange_calendars / pandas_market_calendars (exchange-published calendars); "
            "config schedules verified December 2026. EPEX intraday auction times per EPEX SPOT."
        )
    )
    return output


def _forecast_timeline(
    day: pd.Timestamp, reference: pd.Timestamp, home_timezone: str
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Today's forecast dissemination windows and fixed market events in home time.

    Model windows are anchored to UTC cycles (converted, so DST is automatic);
    fixed events are Berlin-local times, weekday-filtered where applicable.

    Args:
        day (pd.Timestamp): Naive home-timezone date of the report day.
        reference (pd.Timestamp): Naive home-timezone generation time.
        home_timezone (str): IANA timezone all times are displayed in.

    Returns:
        Tuple[pd.DataFrame, pd.DataFrame]: Session bars (Market, Start, End, Label) for the
        strip chart and a summary table (Source, Window, Status, Next).
    """
    home_day = pd.Timestamp(day).normalize()
    day_start = home_day.tz_localize(home_timezone)
    day_end = day_start + pd.Timedelta(days=1)
    generation = pd.Timestamp(reference).tz_localize(home_timezone)
    bars: List[Dict[str, Any]] = []
    lookup: Dict[str, List[Tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for label, (cycles, (start_off, end_off)) in cfg.FORECAST_UPDATE_WINDOWS.items():
        intervals: List[Tuple[pd.Timestamp, pd.Timestamp]] = []
        base_date = (day_start.tz_convert("UTC") - pd.Timedelta(days=1)).date()
        for offset in range(3):
            cycle_date = base_date + pd.Timedelta(days=offset)
            for hour in cycles:
                cycle = pd.Timestamp(f"{cycle_date} {hour:02d}:00", tz="UTC")
                start = (cycle + pd.Timedelta(hours=start_off)).tz_convert(home_timezone)
                end = (cycle + pd.Timedelta(hours=end_off)).tz_convert(home_timezone)
                intervals.append((start, end))
        intervals.sort()
        lookup[label] = intervals
        for start, end in intervals:
            if end > day_start and start < day_end:
                cycle_label = f"{start.tz_convert('UTC'):%d %H}Z".replace(" ", " ")
                bars.append(
                    {
                        "Market": label,
                        "Start": start.tz_localize(None),
                        "End": end.tz_localize(None),
                        "Label": f"{label} window {start:%H:%M}–{end:%H:%M}",
                    }
                )
    for event_label, weekday, clock in cfg.FORECAST_TIMELINE_EVENTS:
        if weekday is not None and home_day.weekday() != weekday:
            continue
        start = pd.Timestamp(f"{home_day.date()} {clock}").tz_localize(home_timezone)
        end = start + pd.Timedelta(minutes=30)
        lookup.setdefault(event_label, []).append((start, end))
        bars.append(
            {
                "Market": event_label,
                "Start": start.tz_localize(None),
                "End": end.tz_localize(None),
                "Label": f"{event_label} {clock}",
            }
        )
    rows: List[Dict[str, Any]] = []
    for label, intervals in lookup.items():
        intervals = sorted(intervals)
        current = next(((s, e) for s, e in intervals if s <= generation < e), None)
        today_segments = [(s, e) for s, e in intervals if e > day_start and s < day_end]
        if current:
            status = "Publishing"
            nxt = min((e for _, e in intervals if e > generation), default=None)
            next_text = f"window ends {nxt:%H:%M}" if nxt is not None else "—"
            window_text = f"{current[0]:%H:%M}–{current[1]:%H:%M}"
        elif today_segments:
            status = "—"
            upcoming = next(((s, e) for s, e in intervals if s > generation), None)
            if upcoming and upcoming[0].date() == home_day.date():
                next_text = f"next {upcoming[0]:%H:%M} (in {int((upcoming[0] - generation).total_seconds() // 3600)}h {int(((upcoming[0] - generation).total_seconds() % 3600) // 60)}m)"
                status = "Waiting"
            else:
                next_text = "tomorrow"
            first, last = today_segments[0], today_segments[-1]
            window_text = f"{first[0]:%H:%M}–{last[1]:%H:%M} ({len(today_segments)}x)"
        else:
            status, window_text, next_text = "—", "—", "—"
        rows.append(
            {
                "Source": label,
                "Window": window_text,
                "Status": status,
                "Next": next_text,
            }
        )
    return pd.DataFrame(bars), pd.DataFrame(rows)


def section_forecast_timeline(win: Window) -> List:
    """When new forecast vintages and market-moving releases land today, Berlin time.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    timezone = cfg.TIMEZONE
    generation = pd.Timestamp.now(tz=timezone).tz_localize(None)
    sessions, summary = _forecast_timeline(win["today"], generation, timezone)
    output: List = [
        st.heading(
            "Forecast Update Timeline",
            f"Model dissemination windows and market events today ({win['today']:%a %d %b %Y}), {timezone}",
        )
    ]
    if sessions.empty:
        output.append(st.note("No forecast windows computed for today."))
        return output
    output.append(
        *_chart_or_note(
            st.session_strip_chart(sessions, now=generation, origin=win["today"]),
            "ForecastTimeline.png",
            height=90 + 30 * sessions["Market"].nunique(),
        )
    )
    if not summary.empty:
        output.append(
            st.build_table(
                summary,
                st.table_style_eurex_events,
                col_widths=[200, 130, 70, 87],
            )
        )
    output.append(
        st.note(
            "Windows are typical dissemination ranges after each UTC cycle (ECMWF IFS/GFS/ICON), "
            "converted to Berlin time; provider ingest (Open-Meteo, Energy-Charts, Energy Quantified) "
            "adds lag and delays happen. Fixed events: EPEX auctions, EIA Wed/Thu, CFTC Fri."
        )
    )
    output.append(
        st.source_note(
            "ECMWF dissemination schedule; NCEP GFS production stats; DWD ICON via Open-Meteo; EPEX SPOT / EIA / CFTC published times."
        )
    )
    return output


def section_event_risk(win: Window) -> List:
    """What can move energy this week: fixtures, macro releases and expiries, Berlin time.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    events = MACRO.get_event_risk(start_date=win["today"], keywords=cfg.ENERGY_EVENT_KEYWORDS)
    heading = st.heading(
        "Event Risk: This Week",
        f"Energy-moving releases and expiries, times {cfg.TIMEZONE}; *** top importance",
    )
    if events.empty:
        return [
            heading,
            st.note("No energy-relevant events or expiries in the coming week."),
            st.source_note("TradingView economic calendar; EIA / CFTC / CME schedules."),
        ]
    shown = events[["Date", "Time", "Event", "Group", "Imp"]].copy()
    bullets: List[str] = []
    expiries = events[events["Group"] == "Expiry"]
    if not expiries.empty:
        bullets.append(
            "<b>Expiries this week:</b> "
            + "; ".join(f"{r['Event']} ({r['Date']} {r['Time']})" for _, r in expiries.iterrows())
            + " — roll/positioning effects can distort spreads into the close."
        )
    fixtures = events[events["Group"] == "Energy fixture"]
    if not fixtures.empty:
        bullets.append(
            "<b>Energy fixtures:</b> "
            + "; ".join(f"{r['Event']} {r['Date']} {r['Time']}" for _, r in fixtures.iterrows())
            + "."
        )
    top_events = events[events["Imp"] == "***"]
    if not top_events.empty:
        bullets.append(
            "<b>Top-importance macro:</b> "
            + "; ".join(f"{r['Event']} ({r['Date']} {r['Time']})" for _, r in top_events.iterrows())
            + "."
        )
    return [
        heading,
        st.build_table(
            shown,
            st.table_style_econ_releases,
            col_widths=[72, 44, 250, 84, 37],
            wrap_cols=["Event"],
        ),
        *st.bullets(bullets),
        st.note(
            "Weekly energy fixtures: EIA petroleum Wed 10:30 ET, EIA gas Thu 10:30 ET, "
            "CFTC Friday 15:30 ET, Baker Hughes Friday 13:00 ET (shown in Berlin time). "
            "WTI last trading = 3 US business days before the 25th of the prior month; "
            "Henry Hub = 3 business days before the 1st of the delivery month (CME specs)."
        ),
        st.source_note("TradingView economic calendar; EIA / CFTC / CME published schedules."),
    ]


def section_energy_prices(win: Window) -> List:
    """Rebased energy price chart plus the energy performance table.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    rebased = MARKET.get_rebased_prices(
        {n: cfg.ENERGY_FUTURES[n] for n in cfg.ENERGY_REBASE_NAMES}
    )
    fig = st.line_chart(
        rebased, "Date", "Index", "Instrument", title_y="Index (start = 100)"
    )
    sections = {
        t: MARKET.get_performance_table(d)
        for t, d in cfg.ENERGY_PERFORMANCE_GROUP.items()
    }
    return [
        st.heading(
            "Energy Prices", f"Rebased to 100, last {cfg.ENERGY_REBASE_DAYS} days"
        ),
        *_chart_or_note(fig, "EnergyRebased.png"),
        st.source_note("Yahoo Finance."),
        st.heading("Energy Performance"),
        st.build_performance_table(sections),
        st.source_note(
            "Yahoo Finance; 7D/30D use calendar days, YtD vs prior year-end close. Carbon ETC is a proxy, not the EUA futures price."
        ),
    ]


def section_energy_spreads(win: Window) -> List:
    """Crack spread, Brent-WTI and TTF-Henry Hub spread panels.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    spreads = MARKET.get_energy_spreads()
    fig = st.panel_chart(spreads)
    return [
        st.heading("Energy Spreads", f"Last {cfg.SPREAD_HISTORY_DAYS} days"),
        *_chart_or_note(fig, "EnergySpreads.png", height=640),
        st.source_note(
            "Yahoo Finance, own calculation. 3-2-1 crack = (2 RBOB + 1 heating oil, x42 gal) - 3 WTI, per barrel of crude; "
            "TTF converted at spot EUR/USD and 0.293071 MWh/MMBtu."
        ),
    ]


def section_power_dayahead(win: Window) -> List:
    """Hourly day-ahead price profiles (overlay of days) and a summary table.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    da = POWER.get_day_ahead_prices()
    da["Day"] = da["Time"].dt.strftime("%a %d.%m.")
    da["Hour"] = da["Time"].dt.hour
    fig = st.line_chart(da, "Hour", "Price", "Day", end_labels=False, title_y="EUR/MWh")
    fig.update_xaxes(dtick=2)
    peak = da[(da["Hour"] >= 8) & (da["Hour"] < 20)]
    summary = (
        da.groupby("Day", sort=False)["Price"]
        .agg(Base="mean", Min="min", Max="max")
        .round(1)
    )
    summary["Peak (08-20)"] = peak.groupby("Day", sort=False)["Price"].mean().round(1)
    summary = summary[["Base", "Peak (08-20)", "Min", "Max"]].reset_index()
    complete_days = da[da["Time"].dt.normalize() < da["Time"].dt.normalize().max()]
    peak_hours = complete_days[complete_days["Time"].dt.hour.between(8, 19)]
    offpeak_hours = complete_days[~complete_days["Time"].dt.hour.between(8, 19)]
    peak_avg = peak_hours["Price"].mean()
    offpeak_avg = offpeak_hours["Price"].mean()
    max_row = (
        complete_days.loc[complete_days["Price"].idxmax()]
        if not complete_days.empty
        else None
    )
    stress_lines = []
    if not complete_days.empty:
        stress_lines.append(
            f"Across {complete_days['Time'].dt.normalize().nunique()} complete days, peak averaged {peak_avg:,.1f} EUR/MWh "
            f"versus off-peak {offpeak_avg:,.1f} EUR/MWh (spread {peak_avg - offpeak_avg:+,.1f}); "
            f"{int((complete_days['Price'] < 0).sum())} negative-price hours."
        )
        stress_lines.append(
            f"Highest hourly price was {max_row['Price']:,.1f} EUR/MWh at {max_row['Time']:%d.%m. %H:%M}."
        )
    return [
        st.heading(
            "Power: German Day-Ahead", "Hourly prices, bidding zone DE-LU, EUR/MWh"
        ),
        *_chart_or_note(fig, "PowerDayAhead.png"),
        st.build_table(
            summary, st.table_style_eurex_events, col_widths=[st.CONTENT_WIDTH / 5] * 5
        ),
        *st.bullets(stress_lines),
        st.source_note(
            "Energy-Charts / Fraunhofer ISE (EPEX SPOT day-ahead auction, 15-min values averaged to hours)."
        ),
    ]


def section_power_generation(win: Window) -> List:
    """Stacked daily generation mix for Germany.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    gen = POWER.get_power_generation()
    fig = st.bar_chart(
        gen,
        "Date",
        "GW",
        "Technology",
        cfg.POWER_COLOR_MAP,
        barmode="stack",
        labels=False,
        title_y="GW (daily avg)",
    )
    avg = gen.groupby("Technology")["GW"].mean()
    res = avg[["Wind", "Solar", "Hydro", "Biomass"]].sum() / avg.sum() * 100
    return [
        st.heading(
            "Power: German Generation Mix",
            f"Daily average net generation, last {cfg.POWER_GENERATION_DAYS} days",
        ),
        *_chart_or_note(fig, "PowerGeneration.png"),
        *st.bullets(
            [
                f"Renewables (wind, solar, hydro, biomass) provided {res:.0f}% of net generation over the period; "
                f"gas {avg['Gas'] / avg.sum() * 100:.0f}%, lignite and hard coal {(avg['Lignite'] + avg['Hard coal']) / avg.sum() * 100:.0f}%."
            ]
        ),
        st.source_note("Energy-Charts / Fraunhofer ISE, public net generation."),
    ]


def section_power_transition_capture(win: Window) -> List:
    """German renewable build-out, battery growth and renewable capture-price performance.

    Args:
        win (Window): Report-window dictionary with the issue date and reporting period.

    Returns:
        List: Report flowables for capacity, storage and capture-price analysis.
    """
    installed = POWER.get_installed_power_transition()
    latest = installed.iloc[-1]
    target_date = pd.Timestamp(cfg.POWER_CAPACITY_TARGET_YEAR, 12, 31)
    capacity_rows = []
    plot = go.Figure()
    colors = {
        "Solar": cfg.THEME["solar"],
        "Wind onshore": cfg.TEAL,
        "Wind offshore": cfg.NAVY,
    }
    for technology, capacity_col in (
        ("Solar", "Solar (GW)"),
        ("Wind onshore", "Wind onshore (GW)"),
        ("Wind offshore", "Wind offshore (GW)"),
    ):
        series = installed[["Date", capacity_col]].dropna()
        if series.empty:
            continue
        current_date = pd.Timestamp(series["Date"].iloc[-1])
        current = float(series[capacity_col].iloc[-1])
        prior = series[series["Date"] <= current_date - pd.DateOffset(years=1)]
        addition_12m = (
            current - float(prior[capacity_col].iloc[-1]) if not prior.empty else np.nan
        )
        target = cfg.POWER_CAPACITY_TARGETS_GW[technology]
        months_remaining = max(
            1,
            (target_date.year - current_date.year) * 12
            + target_date.month
            - current_date.month,
        )
        required_monthly = max(0.0, target - current) / months_remaining
        actual_monthly = addition_12m / 12 if pd.notna(addition_12m) else np.nan
        capacity_rows.append(
            {
                "Technology": technology,
                "Installed GW": current,
                "12M net add GW": addition_12m,
                "Needed monthly GW": required_monthly,
                "Pace": "On track"
                if pd.notna(actual_monthly) and actual_monthly >= required_monthly
                else "Behind",
            }
        )
        plot.add_trace(
            go.Scatter(
                x=series["Date"],
                y=series[capacity_col],
                mode="lines",
                name=technology,
                line={"color": colors[technology]},
            )
        )
        path_start = current_date.normalize()
        plot.add_trace(
            go.Scatter(
                x=[path_start, target_date],
                y=[current, target],
                mode="lines",
                name=f"{technology} path to {cfg.POWER_CAPACITY_TARGET_YEAR}",
                line={"color": colors[technology], "dash": "dash"},
                showlegend=False,
            )
        )
    plot.update_layout(
        title="Installed renewable capacity and linear path to statutory 2030 targets",
        xaxis_title="Month",
        yaxis_title="GW",
        height=330,
        margin={"t": 45, "b": 35},
    )
    capacity_table = pd.DataFrame(capacity_rows)
    if not capacity_table.empty:
        capacity_table = _fmt_cols(
            capacity_table,
            {
                "Installed GW": "{:,.1f}",
                "12M net add GW": "{:+,.1f}",
                "Needed monthly GW": "{:,.2f}",
            },
        )

    battery_col = "Battery storage (GWh)"
    battery = (
        installed[battery_col].dropna()
        if battery_col in installed
        else pd.Series(dtype=float)
    )
    if len(battery) >= 2:
        battery_change = battery.iloc[-1] - battery.iloc[max(0, len(battery) - 13)]
        battery_note = f"Battery energy capacity: {battery.iloc[-1]:,.1f} GWh; 12-month change {battery_change:+,.1f} GWh."
    elif len(battery):
        battery_note = f"Battery energy capacity: {battery.iloc[-1]:,.1f} GWh (history not yet sufficient for a 12-month comparison)."
    else:
        battery_note = "Battery energy capacity is not present in the latest Energy-Charts response."

    capture = POWER.get_renewable_capture_prices()
    capture_shown = _fmt_cols(
        capture,
        {
            "Capture EUR/MWh": "{:,.1f}",
            "Spot avg EUR/MWh": "{:,.1f}",
            "Capture rate %": "{:,.0f}%",
            "Prior capture rate %": "{:,.0f}%",
            "Rate change pp": "{:+,.1f}",
        },
    )
    capture_note = "Capture rate below 100% means generation earned less than the unweighted day-ahead average."
    return [
        st.heading(
            "Power: Transition & Capture",
            "German build-out pace, storage and renewable market value",
        ),
        *_chart_or_note(plot, "PowerCapacityTargets.png", height=370),
        st.build_table(
            capacity_table,
            st.table_style_eurex_events,
            col_widths=_equal_widths(capacity_table, 90),
        ),
        *st.bullets([battery_note]),
        st.note(
            f"<b>Renewable capture prices:</b> generation-weighted day-ahead price for the latest 30 days, alongside the prior 30 days. {capture_note}"
        ),
        st.build_table(
            capture_shown,
            st.table_style_eurex_events,
            col_widths=_equal_widths(capture_shown, 85),
        ),
        st.source_note(
            "Energy-Charts / Fraunhofer ISE (installed capacity and power data, CC BY 4.0); 2030 targets from EEG / WindSeeG."
        ),
    ]


def section_fuel_prices(win: Window) -> List:
    """Current average and median pump prices for E5, E10 and diesel.

    Args:
        win (Window): Report-window dictionary with the issue date and reporting period.

    Returns:
        List: Report flowables for current nationwide pump-price statistics.
    """
    blocks = [
        st.heading(
            "German Fuel Prices", "Current pump prices and long-run weekly history"
        )
    ]
    try:
        national_prices = TANKERKOENIG.get_fuel_price_stats()
        national_shown = _fmt_cols(
            national_prices,
            {
                "Mean EUR/l": "{:,.3f}",
                "Median EUR/l": "{:,.3f}",
                "Min EUR/l": "{:,.3f}",
                "Max EUR/l": "{:,.3f}",
                "Stations": "{:,.0f}",
            },
        ).fillna("—")
        national_as_of = (
            pd.Timestamp(national_prices["Updated"].iloc[0]).strftime(
                "%d %b %Y, %H:%M %Z"
            )
            if national_prices["Updated"].notna().any()
            else "latest reported snapshot"
        )
        blocks.extend(
            [
                st.note(
                    f"<b>Germany-wide snapshot</b> · Tankerkönig · {national_as_of}"
                ),
                st.build_table(
                    national_shown[
                        [
                            "Fuel",
                            "Mean EUR/l",
                            "Median EUR/l",
                            "Min EUR/l",
                            "Max EUR/l",
                            "Stations",
                        ]
                    ],
                    st.table_style_eurex_events,
                    col_widths=_equal_widths(
                        national_shown[
                            [
                                "Fuel",
                                "Mean EUR/l",
                                "Median EUR/l",
                                "Min EUR/l",
                                "Max EUR/l",
                                "Stations",
                            ]
                        ],
                        100,
                    ),
                ),
            ]
        )
    except Exception as tanker_error:  # noqa: BLE001 - keep the local keyless Kiel snapshot available
        blocks.append(
            st.note(
                f"Germany-wide Tankerkönig statistics are unavailable ({type(tanker_error).__name__})."
            )
        )

    # Keep the existing Kiel table in the newsletter regardless of whether the national feed works.
    try:
        prices = INFRANODE_FUEL.get_fuel_price_stats(city="kiel")
        city = str(prices["City"].iloc[0]).replace("-", " ").title()
        shown = _fmt_cols(
            prices,
            {
                "Mean EUR/l": "{:,.3f}",
                "Median EUR/l": "{:,.3f}",
                "Min EUR/l": "{:,.3f}",
                "Max EUR/l": "{:,.3f}",
                "Stations": "{:,.0f}",
            },
        ).fillna("—")
        city_as_of = (
            pd.Timestamp(prices["Updated"].iloc[0]).strftime("%d %b %Y, %H:%M %Z")
            if prices["Updated"].notna().any()
            else "latest reported snapshot"
        )
        city_table = shown[
            ["Fuel", "Mean EUR/l", "Median EUR/l", "Min EUR/l", "Max EUR/l", "Stations"]
        ]
        blocks.extend(
            [
                st.note(
                    f"<b>{city} local prices</b> · open-station snapshot · {city_as_of}"
                ),
                st.build_table(
                    city_table,
                    st.table_style_eurex_events,
                    col_widths=_equal_widths(city_table, 100),
                ),
            ]
        )
    except Exception as city_error:  # noqa: BLE001 - show remaining national and historical data
        blocks.append(
            st.note(
                f"Kiel local fuel-price table is unavailable ({type(city_error).__name__})."
            )
        )

    try:
        history = EU_FUEL_HISTORY.get_fuel_price_history()
        geography = (
            str(history["Geography"].iloc[0])
            if "Geography" in history.columns
            else "Germany"
        )
        unit_order = [
            unit for unit in ("EUR/l", "EUR/t") if unit in set(history["Unit"])
        ]
        chart = make_subplots(
            rows=len(unit_order),
            cols=1,
            shared_xaxes=True,
            subplot_titles=["" for unit in unit_order],
            vertical_spacing=0.12,
        )
        series_colors = {
            "Eurosuper 95 (E5 proxy)": cfg.NAVY,
            "Automotive diesel": cfg.BRAND_COLOR,
            "Heating oil": cfg.TEAL,
            "Motor LPG": cfg.ORANGE,
            "Fuel oil (standard grade)": cfg.THEME["neutral"],
        }
        for row_idx, unit in enumerate(unit_order, start=1):
            for fuel, series in history[history["Unit"] == unit].groupby("Fuel"):
                color = series_colors.get(fuel, "#52677d")
                chart.add_trace(
                    go.Scatter(
                        x=series["Date"],
                        y=series["Value"],
                        name=fuel,
                        mode="lines",
                        line=dict(color=color, width=2),
                    ),
                    row=row_idx,
                    col=1,
                )
                latest = series.dropna(subset=["Value"]).iloc[-1]
                value_text = (
                    f"€{latest['Value']:,.3f}/l"
                    if unit == "EUR/l"
                    else f"€{latest['Value']:,.1f}/t"
                )
                chart.add_annotation(
                    x=latest["Date"],
                    y=latest["Value"],
                    text=f"{value_text} · {latest['Date']:%b %Y}",
                    showarrow=False,
                    xanchor="right",
                    xshift=-7,
                    yshift=0,
                    bgcolor=color,
                    bordercolor=color,
                    borderpad=4,
                    font=dict(color="white", size=9),
                    row=row_idx,
                    col=1,
                )
        st.style_figure(chart)
        chart.update_layout(
            title=dict(
                text=f"Fuel prices · {geography} · weekly history including taxes",
                font=dict(color=cfg.NAVY, size=15),
            ),
            xaxis_title="",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title_text=""),
            margin=dict(l=55, r=35, t=80, b=35),
            hovermode="x unified",
            height=300 * len(unit_order) + 150,
        )
        for row_idx, unit in enumerate(unit_order, start=1):
            chart.update_yaxes(
                title_text=unit,
                tickformat=".2f",
                rangemode="tozero",
                row=row_idx,
                col=1,
            )
        history_scope = (
            "The workbook did not expose a Germany-specific history table, so this chart uses the clearly labeled EU aggregate."
            if geography == "EU average"
            else "The chart shows the German national series."
        )
        chart_height = 300 * len(unit_order) + 150
        blocks.extend(
            [
                st.note(
                    f"Commission weekly history: {', '.join(history['Fuel'].drop_duplicates())}. {history_scope} Eurosuper 95 is a proxy for E5; the source does not publish a separate E10 series. EUR/litre and EUR/tonne products are plotted in separate panels."
                ),
                *_chart_or_note(chart, "FuelPriceHistory.png", height=chart_height),
                st.source_note(
                    "European Commission Weekly Oil Bulletin, historical price developments (weekly, including taxes; liquid products converted from EUR/1,000 litres to EUR/litre). Updated weekly. European Union, CC BY 4.0."
                ),
            ]
        )
    except Exception as history_error:  # noqa: BLE001 - external workbook failures should not hide current tables
        logger.warning(
            "European Commission weekly fuel-price history unavailable: %s",
            history_error,
        )
        blocks.append(
            st.note(
                "Weekly historical fuel prices are currently unavailable from the European Commission workbook."
            )
        )

    blocks.append(
        st.note(
            "Pump prices are EUR per litre and differ from crude-oil or refined-product futures. Current tables show mean, median and open-station Min/Max where available."
        )
    )
    blocks.append(
        st.source_note(
            "Tankerkönig / MTS-K current station prices; InfraNode Kiel snapshot; European Commission Weekly Oil Bulletin history."
        )
    )
    return blocks


def _fmt_cols(df: pd.DataFrame, spec: Dict[str, str]) -> pd.DataFrame:
    """Return a copy of df with the given columns formatted as strings (spec: column -> format string).

    Args:
        df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
        spec (Dict[str, str]): Value used to control or describe spec for this operation.

    Returns:
        pd.DataFrame: DataFrame containing the values and columns described above.
    """
    out = df.copy()
    for col, fmt in spec.items():
        if col in out:
            out[col] = out[col].map(lambda v, f=fmt: "" if pd.isna(v) else f.format(v))
    return out


def _equal_widths(df: pd.DataFrame, first: float = 0.0) -> List[float]:
    """Column widths filling the content width; optional wider first column (in points).

    Args:
        df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
        first (float, optional): Value used to control or describe first for this operation. Defaults to 0.0.

    Returns:
        List[float]: List of output flowables or records described above.
    """
    n = len(df.columns)
    if first:
        return [first] + [(st.CONTENT_WIDTH - first) / (n - 1)] * (n - 1)
    return [st.CONTENT_WIDTH / n] * n


def section_energy_risk(win: Window) -> List:
    """Volatility / range / trend table and a return correlation heatmap.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    risk = MARKET.get_market_risk_table(cfg.ENERGY_FUTURES)
    shown = _fmt_cols(
        risk,
        {
            "Price": "{:,.2f}",
            f"{cfg.VOL_WINDOW}d Vol %": "{:.1f}",
            "Vol pctl": "{:.0f}",
            "52w pos. %": "{:.0f}",
            "vs 50d MA %": "{:+.1f}%",
        },
    )
    out: List = [
        st.heading(
            "Risk Monitor",
            f"Realised volatility, range position and trend, {cfg.VOL_WINDOW}-day window",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 130)
        ),
        st.source_note(
            "Yahoo Finance, own calculation. Vol = annualised standard deviation of daily log returns; percentile vs ~2 years of history; "
            "range position: 0 = 52-week low, 100 = 52-week high."
        ),
    ]
    try:
        vol_surface = MARKET.get_options_vol_surface()
        vol_shown = _fmt_cols(
            vol_surface,
            {
                "ATM IV 30d %": "{:.1f}",
                "25D skew (pp)": "{:+.1f}",
                "IV front %": "{:.1f}",
                "IV back %": "{:.1f}",
                "Expected 1d %": "{:+.1f}%",
            },
        )
        out += [
            Spacer(1, 6),
            st.note("<b>Options-implied volatility</b> (30-day ATM, free delayed feed)"),
            st.build_table(
                vol_shown,
                st.table_style_eurex_events,
                col_widths=_equal_widths(vol_shown, 90),
            ),
            st.source_note(
                "CondorEdge free options surface (delayed, RTH-settled IV; attribution required). "
                "Compare with realised vol above: IV above realised vol = insurance premium / event risk priced in."
            ),
        ]
    except Exception as exc:  # noqa: BLE001 - vol surface is optional context
        logger.info("Options vol surface skipped: %s", exc)
    try:
        detail = MARKET.get_options_vol_detail()
        tenor_rows: List[Dict[str, Any]] = []
        cone_rows: List[Dict[str, Any]] = []
        for asset_key, payload in detail.items():
            label = payload.get("short_label", asset_key)
            for tenor in payload.get("tenors") or []:
                tenor_rows.append(
                    {
                        "Asset": label,
                        "Tenor": tenor.get("label"),
                        "ATM IV %": tenor.get("atm_vol_pct"),
                        "25D skew (pp)": tenor.get("rr_25d_pct"),
                        "VRP (pp)": pd.to_numeric(tenor.get("atm_vol_pct"), errors="coerce")
                        - pd.to_numeric(tenor.get("realized_vol_20d_pct"), errors="coerce")
                        if pd.notna(tenor.get("atm_vol_pct")) and pd.notna(tenor.get("realized_vol_20d_pct"))
                        else np.nan,
                    }
                )
            for horizon, cone in (payload.get("one_sigma_cone") or {}).items():
                cone_rows.append(
                    {
                        "Asset": label,
                        "Horizon": str(horizon).upper(),
                        "Forward": cone.get("forward"),
                        "±1σ low": cone.get("low"),
                        "±1σ high": cone.get("high"),
                        "Move %": cone.get("move_pct"),
                    }
                )
        if tenor_rows:
            tenor_frame = _fmt_cols(
                pd.DataFrame(tenor_rows),
                {"ATM IV %": "{:.1f}", "25D skew (pp)": "{:+.1f}", "VRP (pp)": "{:+.1f}"},
            )
            out += [
                Spacer(1, 6),
                st.note("<b>IV term structure &amp; event premium</b> (7d vs 30d ATM; VRP = IV − 20d realised vol, pp)"),
                st.build_table(tenor_frame, st.table_style_eurex_events, col_widths=_equal_widths(tenor_frame, 80)),
            ]
        if cone_rows:
            cone_frame = _fmt_cols(
                pd.DataFrame(cone_rows),
                {"Forward": "{:,.2f}", "±1σ low": "{:,.2f}", "±1σ high": "{:,.2f}", "Move %": "{:.1f}%"},
            )
            out += [
                Spacer(1, 6),
                st.note("<b>Expected-move cones</b> (±1σ from the options surface; event windows inherit the nearest tenor)"),
                st.build_table(cone_frame, st.table_style_eurex_events, col_widths=_equal_widths(cone_frame, 80)),
            ]
    except Exception as exc:  # noqa: BLE001 - vol detail is optional context
        logger.info("Options vol detail skipped: %s", exc)
    # Show the VIX level against its own trailing distribution so the current
    # reading has context beyond a single point-in-time quote.
    vix_history = MARKET.get_price_history(
        {"VIX": cfg.YF_TICKER_DICT["CBOE Volatility Index"]},
        cfg.ANALYTICS_HISTORY_DAYS,
    )["VIX"].dropna()
    if not vix_history.empty:
        vix_q20, vix_q80 = vix_history.quantile([0.20, 0.80])
        vix_latest = vix_history.iloc[-1]
        vix_rank = (
            ((vix_history < vix_latest).sum() + 0.5 * (vix_history == vix_latest).sum())
            / len(vix_history)
            * 100
        )
        vix_fig = go.Figure()
        vix_fig.add_trace(
            go.Scatter(
                x=vix_history.index,
                y=vix_history.values,
                mode="lines",
                name="VIX",
                line={"color": cfg.NAVY, "width": 2.2},
            )
        )
        for value, label in (
            (vix_q20, "20th percentile"),
            (vix_q80, "80th percentile"),
        ):
            vix_fig.add_trace(
                go.Scatter(
                    x=[vix_history.index[0], vix_history.index[-1]],
                    y=[value, value],
                    mode="lines",
                    name=f"{label} ({value:.1f})",
                    line={"color": cfg.TEAL, "dash": "dot", "width": 1.5},
                )
            )
        vix_fig.add_trace(
            go.Scatter(
                x=[vix_history.index[-1]],
                y=[vix_latest],
                mode="markers",
                name=f"Latest {vix_latest:.1f} · {vix_rank:.0f}th pctile",
                marker={"color": cfg.ORANGE, "size": 8},
            )
        )
        vix_fig.update_layout(
            template="plotly_white",
            height=300,
            title=f"CBOE VIX · latest {vix_latest:.1f} · {vix_rank:.0f}th historical percentile",
            margin={"t": 55, "b": 35, "l": 55, "r": 20},
            legend={"orientation": "h", "y": 1.12, "x": 0},
        )
        vix_fig.update_yaxes(title_text="VIX index points", rangemode="tozero")
        out += [
            Spacer(1, 6),
            st.heading(
                "CBOE Volatility Index (VIX)",
                f"Daily close · trailing {cfg.ANALYTICS_HISTORY_DAYS} calendar days",
            ),
            *_chart_or_note(vix_fig, "VIXHistory.png", height=300),
            st.source_note(
                "Yahoo Finance (^VIX). Dotted lines show the 20th and 80th percentiles over the displayed history; the latest percentile uses a mid-rank for tied values."
            ),
        ]
    corr = MARKET.get_correlation_matrix()
    history = MARKET.get_price_history(
        cfg.CORRELATION_TICKERS, cfg.CORRELATION_DAYS + 60
    )
    returns = history.pct_change().dropna()
    recent, prior = returns.tail(30), returns.iloc[-60:-30]
    pairs = [
        ("Brent", "WTI"),
        ("Brent", "Heating Oil"),
        ("TTF", "Henry Hub"),
        ("TTF", "Carbon ETC"),
        ("Brent", "Energy Equities"),
        ("TTF", "EUR/USD"),
    ]
    relation_rows = []
    for left, right in pairs:
        if left not in recent or right not in recent:
            continue
        now_corr = recent[left].corr(recent[right])
        old_corr = (
            prior[left].corr(prior[right])
            if left in prior and right in prior
            else float("nan")
        )
        relation_rows.append(
            {
                "Pair": f"{left} / {right}",
                "Recent 30d": now_corr,
                "Prior 30d": old_corr,
                "Change": now_corr - old_corr if pd.notna(old_corr) else float("nan"),
            }
        )
    relation = _fmt_cols(
        pd.DataFrame(relation_rows),
        {"Recent 30d": "{:+.2f}", "Prior 30d": "{:+.2f}", "Change": "{:+.2f}"},
    )
    out += [
        Spacer(1, 6),
        st.heading(
            "Cross-Asset Correlation",
            f"Daily returns, last {cfg.CORRELATION_DAYS} days",
        ),
        *_chart_or_note(st.heatmap_chart(corr), "Correlation.png", height=420),
        st.heading(
            "Cross-Market Signal Changes",
            "Daily return correlations: latest 30 trading days vs prior 30",
        ),
        st.build_table(
            relation,
            st.table_style_eurex_events,
            col_widths=_equal_widths(relation, 130),
        ),
        st.source_note(
            "Yahoo Finance. Values near +1 moved together; near -1 moved oppositely; near 0 had little linear co-movement. Correlation describes the sample and is not predictive."
        ),
    ]
    return out


def section_curve_structure(win: Window) -> List:
    """Forward curves of WTI and Henry Hub plus a contango / backwardation summary table.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out: List = [
        st.heading(
            "Forward Curves & Term Structure", "Latest settlement per contract month"
        )
    ]
    curves: Dict[str, pd.DataFrame] = {}
    for label, root in cfg.COMMODITY_FUTURES.items():
        curve = MARKET.get_commodity_futures_curve(root, label)
        curves[label] = curve
        fig = st.line_chart(
            curve, "Expiry", "Close", "Underlying", markers=True, end_labels=False
        )
        out += _chart_or_note(fig, f"Curve_{root}.png", height=300)
    summary = _fmt_cols(
        MARKET.get_curve_structure(curves),
        {
            "Front": "{:,.2f}",
            "M3 vs front %": "{:+.1f}%",
            "M6 vs front %": "{:+.1f}%",
            "M12 vs front %": "{:+.1f}%",
            "Front 1W %": "{:+.1f}%",
            "M6 spread 1W change (pp)": "{:+.1f} pp",
        },
    )
    if not summary.empty:
        out += [
            st.build_table(
                summary,
                st.table_style_eurex_events,
                col_widths=_equal_widths(summary, 130),
            )
        ]
    try:
        liquidity_frames = [
            MARKET.get_contract_liquidity(root, label)
            for label, root in cfg.COMMODITY_FUTURES.items()
        ]
        liquidity = pd.concat([f for f in liquidity_frames if not f.empty], ignore_index=True)
        if not liquidity.empty:
            shown_liq = _fmt_cols(
                liquidity[["Market", "Contract", "Close", "Volume", "Volume 5d avg", "Share %"]],
                {"Close": "{:,.2f}", "Volume": "{:,.0f}", "Volume 5d avg": "{:,.0f}", "Share %": "{:.1f}%"},
            )
            out += [
                Spacer(1, 6),
                st.note("<b>Contract liquidity &amp; roll state</b> (Yahoo individual-contract volume; OI not exposed by this feed)"),
                st.build_table(
                    shown_liq,
                    st.table_style_eurex_events,
                    col_widths=_equal_widths(shown_liq, 90),
                ),
            ]
    except Exception as exc:  # noqa: BLE001 - liquidity context is optional
        logger.info("Contract liquidity skipped: %s", exc)
    try:
        eq_liq = EQ.get_settlement_liquidity()
        if not eq_liq.empty:
            shown_eq = _fmt_cols(
                eq_liq[["Market", "Contract", "Settlement", "Volume", "Open Interest", "OI share %"]],
                {"Settlement": "{:,.2f}", "Volume": "{:,.0f}", "Open Interest": "{:,.0f}", "OI share %": "{:.1f}%"},
            )
            out += [
                Spacer(1, 6),
                st.note("<b>EQ listed-contract liquidity</b> (settlement, volume and open interest by listed month)"),
                st.build_table(
                    shown_eq.head(24),
                    st.table_style_eurex_events,
                    col_widths=_equal_widths(shown_eq, 90),
                ),
            ]
    except Exception as exc:  # noqa: BLE001 - EQ liquidity is optional
        logger.info("EQ contract liquidity skipped: %s", exc)
    return out + [
        st.source_note(
            "Yahoo Finance (NYMEX contracts); weekly changes compare with the close five trading sessions earlier where available. Missing contracts are omitted. M12 uses the last listed contract if fewer than 12 are available. Contango = deferred contracts above front "
            "(storage / weak prompt demand); backwardation = tight prompt market. Yahoo exposes no per-contract OI; EQ OI is shown where subscribed."
        )
    ]


def section_us_fundamentals(win: Window) -> List:
    """EIA weekly inventories vs the 5-year average, with seasonal band charts.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    summary = FUNDAMENTALS.get_eia_summary()
    try:
        calendar = MACRO.get_economic_calendar(start_date=win["today"] - pd.Timedelta(days=7), coming_days=8)
    except Exception as exc:  # noqa: BLE001 - surprise column is optional
        logger.info("EIA surprise calendar unavailable: %s", exc)
        calendar = pd.DataFrame()
    surprises = FUNDAMENTALS.get_eia_surprises(summary, calendar)
    if not surprises.empty:
        summary = summary.merge(surprises[["Series", "Consensus", "Surprise"]], on="Series", how="left")
    shown = _fmt_cols(
        summary,
        {
            "Level": "{:,.1f}",
            "w/w": "{:+,.1f}",
            "5y avg": "{:,.1f}",
            "vs 5y avg %": "{:+.1f}%",
            "Consensus": "{:+,.1f}",
            "Surprise": "{:+,.1f}",
        },
    )
    out: List = [
        st.heading(
            "US Fundamentals", "EIA weekly petroleum status and natural gas storage"
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 140)
        ),
    ]
    if not surprises.empty:
        out.append(
            st.note(
                "<b>Surprise:</b> actual weekly change minus TradingView consensus (same units). "
                "Negative = tighter than expected (long-friendly); positive = looser than expected."
            )
        )
    for label in cfg.EIA_BAND_SERIES:
        try:
            unit = cfg.EIA_SERIES[label][3]
            band = FUNDAMENTALS.get_eia_seasonal_band(label)
            out += [
                Spacer(1, 6),
                st.note(
                    f"<b>{label}</b> ({unit}): current year vs {cfg.EIA_BAND_YEARS}-year range"
                ),
                *_chart_or_note(
                    st.band_chart(band, unit),
                    f"EIA_{abs(hash(label)) % 10000}.png",
                    height=300,
                ),
            ]
        except Exception as exc:  # noqa: BLE001
            logger.warning("EIA band %s skipped: %s", label, exc)
    return out + [
        st.source_note(
            "US Energy Information Administration. Stocks in the table are in the unit shown; 5y average = same ISO week, prior five years."
        )
    ]


def section_positioning(win: Window) -> List:
    """CFTC managed-money positioning summary and net position history.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    pos = FUNDAMENTALS.get_cftc_positioning()
    summ = FUNDAMENTALS.get_positioning_summary(pos)
    shown = _fmt_cols(
        summ,
        {
            "Net (contracts)": "{:,.0f}",
            "w/w": "{:+,.0f}",
            "Net % OI": "{:+.1f}%",
            "3y percentile": "{:.0f}",
        },
    )
    panels = []
    for m in cfg.CFTC_PLOT_MARKETS:
        g = (
            pos[pos["Market"] == m]
            .set_index("Date")[["Net"]]
            .rename(columns={"Net": m})
        )
        if not g.empty:
            panels.append(
                {
                    "title": f"{m}: managed-money net position (contracts)",
                    "df": g,
                    "colors": [cfg.NAVY if i == 0 else cfg.TEAL for i in range(1)],
                }
            )
    crowded = summ[(summ["3y percentile"] >= 90) | (summ["3y percentile"] <= 10)]
    positioning_note = (
        [
            "Positioning extremes: "
            + "; ".join(
                f"{r['Market']} at {r['3y percentile']:.0f}th percentile (weekly net change {r['w/w']:+,.0f} contracts)"
                for _, r in crowded.iterrows()
            )
            + ". Extremes can increase squeeze or liquidation risk; they are not directional signals on their own."
        ]
        if not crowded.empty
        else [
            "No listed market is currently below the 10th or above the 90th percentile of its three-year managed-money net position."
        ]
    )
    out: List = [
        st.heading("Positioning", "CFTC disaggregated futures-only, managed money"),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 130)
        ),
        *st.bullets(positioning_note),
    ]
    if panels:
        out += [
            Spacer(1, 6),
            *_chart_or_note(
                st.multi_panel_chart(panels, "{:,.0f}"),
                "CFTCNet.png",
                height=200 + 190 * len(panels),
            ),
        ]
    out += [
        st.source_note(
            "CFTC Commitments of Traders (Tuesday positions, published Friday). Percentile ranks the net position within the last 3 years; "
            "extremes (below 10 or above 90) often precede squeezes or liquidation."
        )
    ]
    try:
        esma = FUNDAMENTALS.get_esma_energy_positioning()
        if esma.empty:
            out += [
                st.heading(
                    "European Energy Positioning (ESMA)",
                    "Weekly position reports across energy derivatives",
                ),
                st.note(
                    "The ESMA endpoint returned no matching energy-contract observations for the configured history."
                ),
            ]
        else:
            summary_rows = []
            markets = esma["Market"].drop_duplicates().tolist()
            chart_flowables = []
            contracts_per_chart = 3
            market_chunks = [
                markets[i : i + contracts_per_chart]
                for i in range(0, len(markets), contracts_per_chart)
            ]
            for chunk_no, chunk in enumerate(market_chunks, start=1):
                fig = make_subplots(
                    rows=len(chunk),
                    cols=1,
                    shared_xaxes=True,
                    vertical_spacing=0.08,
                    subplot_titles=chunk,
                )
                for row_no, market in enumerate(chunk, start=1):
                    g = esma[esma["Market"] == market].sort_values("Date")
                    latest = g.iloc[-1]
                    q20, q80 = g["Financial Net % OI"].quantile([0.20, 0.80])
                    historical = g["Financial Net % OI"].dropna()
                    # Mid-rank ties so a flat/zero history reports a neutral 50th
                    # percentile instead of a misleading 100th percentile.
                    below = (historical < latest["Financial Net % OI"]).sum()
                    tied = (historical == latest["Financial Net % OI"]).sum()
                    pctile = (
                        (below + 0.5 * tied) / len(historical) * 100
                        if len(historical)
                        else np.nan
                    )
                    prior = g[g["Date"] < latest["Date"]]
                    week_change = (
                        latest["Financial Net % OI"]
                        - prior.iloc[-1]["Financial Net % OI"]
                        if not prior.empty
                        else np.nan
                    )
                    summary_rows.append(
                        {
                            "Contract": latest["Contract"],
                            "MIC": latest["MIC"],
                            "As of": latest["Date"].strftime("%d %b %Y"),
                            "Fin. net % OI": latest["Financial Net % OI"],
                            "w/w pp": week_change,
                            "20th pct. % OI": q20,
                            "80th pct. % OI": q80,
                            "History pctile": pctile,
                            "Commercial net % OI": latest["Commercial Net % OI"],
                        }
                    )
                    x = [g["Date"].iloc[0], g["Date"].iloc[-1]]
                    fig.add_trace(
                        go.Scatter(
                            x=x,
                            y=[q20, q20],
                            mode="lines",
                            line={"color": "#9aa6b2", "dash": "dot", "width": 1},
                            name="20th historic percentile",
                            showlegend=row_no == 1,
                            hoverinfo="skip",
                        ),
                        row=row_no,
                        col=1,
                    )
                    fig.add_trace(
                        go.Scatter(
                            x=x,
                            y=[q80, q80],
                            mode="lines",
                            line={"color": "#9aa6b2", "dash": "dot", "width": 1},
                            name="80th historic percentile",
                            showlegend=row_no == 1,
                            hoverinfo="skip",
                        ),
                        row=row_no,
                        col=1,
                    )
                    fig.add_trace(
                        go.Scatter(
                            x=g["Date"],
                            y=g["Financial Net % OI"],
                            mode="lines",
                            line={"color": cfg.NAVY, "width": 1.8},
                            name="Financial net % OI",
                            showlegend=row_no == 1,
                        ),
                        row=row_no,
                        col=1,
                    )
                    fig.add_trace(
                        go.Scatter(
                            x=[latest["Date"]],
                            y=[latest["Financial Net % OI"]],
                            mode="markers",
                            marker={"color": cfg.TEAL, "size": 7},
                            name="Latest",
                            showlegend=row_no == 1,
                        ),
                        row=row_no,
                        col=1,
                    )
                    fig.update_yaxes(
                        title_text="% OI", row=row_no, col=1, zeroline=True
                    )
                # Reserve room above the first panel for the figure title, the
                # two-row legend and the first subplot title, stacked with
                # clear spacing instead of overlapping. The extra top margin
                # is added to the height so the panels keep their size.
                top_margin = 150
                bottom_margin = 35
                chart_height = 225 + 145 * len(chunk)
                plot_height = chart_height - top_margin - bottom_margin
                # Legend y is a fraction of the plot area; convert a 48px
                # offset above the top panel (leaving room for its subplot
                # title) so the gap stays constant for shorter final chunks.
                legend_y = 1 + 48 / plot_height
                fig.update_layout(
                    height=chart_height,
                    template="plotly_white",
                    margin={"t": top_margin, "b": bottom_margin, "l": 65, "r": 20},
                    # Pin the title to the top of the figure; by default
                    # Plotly places it just above the plot area, between
                    # the legend rows.
                    title=dict(
                        text=f"EEX positioning history · contracts {chunk_no}/{len(market_chunks)} · 20th / 80th percentiles",
                        y=0.99,
                        yanchor="top",
                    ),
                    legend={
                        "orientation": "h",
                        "yanchor": "bottom",
                        "y": legend_y,
                        "x": 0,
                        "xanchor": "left",
                    },
                )
                chart_flowables += _chart_or_note(
                    fig, f"ESMAEnergyCOT_{chunk_no:02d}.png", height=chart_height
                )
            summary = pd.DataFrame(summary_rows)
            shown_esma = _fmt_cols(
                summary,
                {
                    "Fin. net % OI": "{:+.1f}%",
                    "w/w pp": "{:+.1f}",
                    "20th pct. % OI": "{:+.1f}%",
                    "80th pct. % OI": "{:+.1f}%",
                    "History pctile": "{:.0f}",
                    "Commercial net % OI": "{:+.1f}%",
                },
            )
            out += [
                st.heading(
                    "European Energy Positioning (ESMA)",
                    "Current financial positioning against each contract's historical range",
                ),
                st.build_table(
                    shown_esma,
                    st.table_style_eurex_events,
                    col_widths=[128, 30, 58, 40, 32, 40, 40, 42, st.CONTENT_WIDTH - 410],
                    wrap_cols=["Contract"],
                ),
                *chart_flowables,
                st.note(
                    "Net positions are financial long minus short as a percentage of open interest, using the ESMA ‘Other’ (non-risk-reducing) classification. Dotted benchmarks are each contract's 20th and 80th percentiles over the requested history window (up to three years; the ESMA feed may have less history for some contracts). ESMA reports cover eligible published contracts; positioning is context, not a directional signal."
                ),
                st.source_note(
                    "ESMA Commodity Derivatives Weekly Position Reporting System (MiFID II Article 58); weekly positions are published Thursday and usually refer to the prior week."
                ),
            ]
    except Exception as exc:  # noqa: BLE001 - preserve the established CFTC panel if ESMA is unavailable
        out += [
            st.heading("European Energy Positioning (ESMA)"),
            st.note(
                f"ESMA energy positions could not be loaded: {type(exc).__name__}: {exc}"
            ),
        ]
    return out


def section_power_fundamentals(win: Window) -> List:
    """German price statistics and the relation of price to renewable share and residual load.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    pf = POWER.get_power_fundamentals()
    stats = _fmt_cols(
        POWER.get_power_price_stats(pf),
        {"Avg": "{:,.1f}", "P10": "{:,.1f}", "P90": "{:,.1f}", "Max": "{:,.0f}"},
    )
    pf = pf.copy()
    pf["Bucket"] = pd.cut(
        pf["Residual"],
        bins=[-100, 15, 25, 35, 45, 100],
        labels=["< 15 GW", "15-25", "25-35", "35-45", "> 45 GW"],
    )
    by = (
        pf.groupby("Bucket", observed=True)["Price"]
        .agg(["mean", "count"])
        .reset_index()
    )
    by["mean"] = by["mean"].round(1)
    by["Bucket"] = by["Bucket"].astype(str)
    by["Share of hours"] = (by["count"] / by["count"].sum() * 100).round(0)
    fig = st.bar_chart(
        by.assign(Series="Avg price"),
        "Bucket",
        "mean",
        "Series",
        {"Avg price": cfg.BRAND_COLOR},
        title_y="EUR/MWh",
    )
    fig.update_layout(showlegend=False)
    corr = pf[["Price", "Residual"]].corr().iloc[0, 1]
    lines = [
        f"Over the last {cfg.POWER_FUNDAMENTALS_DAYS} days, hourly price and residual load (load minus wind and solar) show a correlation of {corr:.2f}.",
        (
            f"Hours with residual load below 15 GW averaged {by.loc[by['Bucket'] == '< 15 GW', 'mean'].iloc[0]:,.0f} EUR/MWh"
            if (by["Bucket"] == "< 15 GW").any()
            else "No hours with residual load below 15 GW in the window."
        ),
        (
            f"Hours with residual load above 45 GW averaged {by.loc[by['Bucket'] == '> 45 GW', 'mean'].iloc[0]:,.0f} EUR/MWh."
            if (by["Bucket"] == "> 45 GW").any()
            else "No hours with residual load above 45 GW in the window."
        ),
    ]
    if len(pf) >= 30 and pf["Residual"].nunique() > 1:
        slope, intercept = np.polyfit(pf["Residual"], pf["Price"], 1)
        fitted = slope * pf["Residual"] + intercept
        ss_res = ((pf["Price"] - fitted) ** 2).sum()
        ss_tot = ((pf["Price"] - pf["Price"].mean()) ** 2).sum()
        r2 = 1 - ss_res / ss_tot if ss_tot else float("nan")
        lines.append(
            f"<b>Observed sensitivity:</b> a 5 GW increase in residual load corresponded to about {5 * slope:+.1f} EUR/MWh in the fitted mean price (R² {r2:.2f}); "
            "this is an in-sample linear sensitivity, not a price forecast. Lower wind/solar output would raise residual load by the same amount, all else equal."
        )
    return [
        st.heading("Power: Price Statistics & Drivers", "German day-ahead, EUR/MWh"),
        st.build_table(
            stats, st.table_style_eurex_events, col_widths=_equal_widths(stats, 90)
        ),
        KeepTogether(
            [
                st.note("<b>Average day-ahead price by residual load bucket</b>"),
                *_chart_or_note(fig, "PriceByResidual.png", height=300),
            ]
        ),
        *st.bullets(lines),
        st.source_note(
            "Energy-Charts / Fraunhofer ISE. Residual load = grid load minus wind and solar; it is the demand the dispatchable fleet has to cover, "
            "so it is the main short-term price driver."
        ),
    ]


def section_spark_spread(win: Window) -> List:
    """Clean spark spread: German baseload power vs gas and carbon cost of a CCGT.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    df = POWER.get_clean_spark_spread()
    panels = [
        {
            "title": "Baseload power vs fuel and carbon cost (EUR/MWh)",
            "df": df[["Power", "Gas cost", "Carbon cost"]],
            "colors": [cfg.BRAND_COLOR, cfg.NAVY, cfg.TEAL],
        },
        {
            "title": "Clean spark spread (EUR/MWh)",
            "df": df[["Clean spark spread"]],
            "kind": "bar",
        },
    ]
    last = df["Clean spark spread"].dropna()
    return [
        st.heading(
            "Clean Spark Spread",
            f"Gas-fired generation margin, last {cfg.SPARK_HISTORY_DAYS} days",
        ),
        *_chart_or_note(st.multi_panel_chart(panels), "SparkSpread.png", height=620),
        *st.bullets(
            [
                f"Latest daily clean spark spread {last.iloc[-1]:,.1f} EUR/MWh; 7-day average {last.tail(7).mean():,.1f}, "
                f"30-day average {last.tail(30).mean():,.1f}."
            ]
        ),
        st.source_note(
            f"Own calculation: power - TTF / {cfg.GAS_PLANT_EFFICIENCY:.0%} - carbon x {cfg.GAS_CO2_T_PER_MWH_TH} / {cfg.GAS_PLANT_EFFICIENCY:.0%}. "
            "TTF front-month and the carbon ETC are Yahoo Finance proxies (not EEX / ICE settlements); treat levels as indicative."
        ),
    ]


def section_energy_news(win: Window) -> List:
    """Energy headlines from dedicated feeds plus keyword matches in general news.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    news = NEWS.get_energy_news(win["news_since"])
    body = [st.note("No energy news available.")] if news.empty else []
    if not news.empty:
        topic_counts = news["Topic"].value_counts()
        summary = ", ".join(
            f"{topic}: {count}" for topic, count in topic_counts.items()
        )
        body += [
            st.note(f"<b>Headline mix by topic:</b> {summary}."),
            st.build_news_table(news),
        ]
    return [
        st.heading(
            "Energy Headlines",
            "Last 24 hours"
            if cfg.NEWS_LOOKBACK_DAYS == 1
            else f"Last {cfg.NEWS_LOOKBACK_DAYS} days",
        ),
        *body,
        st.source_note(
            "OilPrice, Rigzone, EIA, EnergyIntel, CNBC, Utility Dive, Clean Energy Wire and keyword matches in general feeds."
        ),
    ]


# ----------------------------------------------------------------------------
# MACRO / RATES sections
# ----------------------------------------------------------------------------
def section_news(win: Window) -> List:
    """General market news plus Trading Economics headlines.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out = [st.heading("Market News: Global")]
    news = NEWS.get_market_news(win["news_since"])
    out += (
        [st.build_news_table(news)]
        if not news.empty
        else [st.note("No news available.")]
    )
    te = NEWS.get_economics_news(win["news_since"])
    if not te.empty:
        out += [st.heading("Trading Economics Headlines"), st.build_news_table(te)]
    return out


def section_eurex_events(win: Window) -> List:
    """Eurex last-trading-day events of the configured instruments over the coming weeks.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    horizon_end = win["day_start_tz"] + pd.Timedelta(days=cfg.EUREX_EVENT_HORIZON_DAYS)
    events = NEWS.get_eurex_events(win["day_start_tz"], horizon_end)
    out = [
        st.heading(
            "Eurex Events: Last Trading Day",
            f"Configured instruments, next {cfg.EUREX_EVENT_HORIZON_DAYS} days",
        )
    ]
    return out + (
        [st.build_table(events, st.table_style_eurex_events)]
        if not events.empty
        else [st.note(f"No relevant expiries in the next {cfg.EUREX_EVENT_HORIZON_DAYS} days.")]
    )


def section_central_banks(win: Window) -> List:
    """Central bank policy rates (BIS) with the last move.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    rates = _fmt_cols(
        MACRO.get_central_bank_rates(),
        {"Rate %": "{:.2f}", "Previous %": "{:.2f}", "Change (bp)": "{:+.0f}"},
    )
    return [
        st.heading(
            "Global Central Bank Rates", "Policy rates and the most recent change"
        ),
        st.build_table(
            rates, st.table_style_eurex_events, col_widths=_equal_widths(rates, 130)
        ),
        st.source_note(
            "Bank for International Settlements, central bank policy rates (daily series)."
        ),
    ]


def section_gas_storage(win: Window) -> List:
    """EU / country gas storage fill levels versus the 5-year average (GIE AGSI+, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    summary = GAS.get_gas_storage_summary()
    shown = _fmt_cols(
        summary,
        {
            "Fill %": "{:.1f}",
            "1W (pp)": "{:+.1f}",
            "Gas TWh": "{:,.0f}",
            "vs 5y (pp)": "{:+.1f}",
            "Net GWh/d": "{:+,.0f}",
        },
    )
    eu = summary.set_index("Region").loc["EU"]
    out: List = [
        st.heading("EU Gas Storage", "GIE AGSI+, fill level of working gas volume"),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 100)
        ),
        *st.bullets(
            [
                f"EU storage is {eu['Fill %']:.1f}% full, {abs(eu['vs 5y (pp)']):.1f} pp "
                f"{'above' if eu['vs 5y (pp)'] >= 0 else 'below'} the 5-year average for this week; "
                f"net {'injection' if eu['Net GWh/d'] >= 0 else 'withdrawal'} of {abs(eu['Net GWh/d']):,.0f} GWh/d."
            ]
        ),
    ]
    for region in cfg.GAS_STORAGE_PLOT_REGIONS:
        out += [
            Spacer(1, 6),
            st.note(
                f"<b>{region}</b>: fill level (%), current year vs {GAS.GAS_STORAGE_BAND_YEARS}-year range"
            ),
            *_chart_or_note(
                st.band_chart(GAS.get_gas_storage_band(region), "% full"),
                f"GasStorage_{region}.png",
                height=300,
            ),
        ]
    flows = GAS.get_gas_storage_flows("EU")
    flow_now = flows["Net"].tail(7).mean()
    flow_prev = flows["Net"].iloc[-14:-7].mean()
    flow_30d = flows["Net"].tail(30).mean()
    out += [
        Spacer(1, 6),
        st.note(
            "<b>EU</b>: daily net injection (+) / withdrawal (-) and use of technical capacity, last 60 gas days"
        ),
        *_chart_or_note(
            st.multi_panel_chart(
                [
                    {
                        "title": "Net injection / withdrawal (GWh/d)",
                        "df": flows[["Net"]],
                        "kind": "bar",
                    },
                    {
                        "title": "Utilisation of technical capacity (%)",
                        "df": flows[["Inj utilisation %", "Wd utilisation %"]],
                        "kind": "line",
                    },
                ]
            ),
            "GasStorageFlows.png",
            height=460,
        ),
    ]
    out += [
        *st.bullets(
            [
                f"<b>Weekly balance:</b> EU storage net flow averaged {flow_now:+,.0f} GWh/d over the latest 7 days versus "
                f"{flow_prev:+,.0f} GWh/d in the prior 7 days and {flow_30d:+,.0f} GWh/d over 30 days. Positive means injections."
            ]
        )
    ]
    try:
        weather = WEATHER.get_daily_outlook()
        out += [
            st.note(
                f"<b>Weather demand context:</b> the next 7-day German outlook contains "
                f"{weather['Heating degree days'].sum():.0f} heating degree days; this is a directional demand indicator, not a gas-demand forecast."
            )
        ]
    except Exception as exc:  # noqa: BLE001 - weather is an optional context series
        logger.info("Gas storage weather context skipped: %s", exc)
    scenarios = pd.DataFrame(
        [
            {
                "Scenario": "Colder weather",
                "Assumption": "Heating demand runs above the current outlook",
                "Directional read": "More gas burn; tighter prompt gas and power balance",
            },
            {
                "Scenario": "Lower wind",
                "Assumption": "German wind output falls 5 GW, all else equal",
                "Directional read": "Residual load rises 5 GW; see empirical power sensitivity below",
            },
            {
                "Scenario": "Tighter storage",
                "Assumption": "EU fill is below its 5-year norm and net withdrawals persist",
                "Directional read": "Less storage buffer; greater exposure to supply or weather shocks",
            },
        ]
    )
    out += [
        st.note("<b>Scenario checks</b> (qualitative sensitivities; no price targets)"),
        st.build_table(
            scenarios,
            st.table_style_eurex_events,
            col_widths=[90, 215, st.CONTENT_WIDTH - 305],
            wrap_cols=["Assumption", "Directional read"],
        ),
    ]
    outlook = GAS.get_gas_storage_outlook("EU")
    shown_o = _fmt_cols(
        outlook, {"Flow run-rate %": "{:.1f}", "Prior-year analog %": "{:.1f}"}
    )
    out += [
        Spacer(1, 6),
        st.note(
            "<b>EU fill-level outlook</b> (mechanical extrapolation, not a forecast)"
        ),
        st.build_table(
            shown_o, st.table_style_eurex_events, col_widths=_equal_widths(shown_o, 100)
        ),
    ]
    return out + [
        st.source_note(
            "Gas Infrastructure Europe, AGSI+. 5y average = same ISO week of the prior five years. Flow run-rate: last "
            "7-day net flow continues; analog: average fill change over the same dates of the prior three years."
        )
    ]


def section_lng(win: Window) -> List:
    """EU / country LNG send-out and tank levels (GIE ALSI, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    summary = GAS.get_lng_summary()
    shown = _fmt_cols(
        summary,
        {
            "Send-out GWh/d": "{:,.0f}",
            "7d avg": "{:,.0f}",
            "30d avg": "{:,.0f}",
            "Utilisation %": "{:.0f}",
            "Tank fill %": "{:.0f}",
        },
    )
    eu = GAS.get_lng("EU")
    sendout_7d = eu["Send-out GWh/d"].tail(7).mean()
    sendout_prev7d = eu["Send-out GWh/d"].iloc[-14:-7].mean()
    frame = pd.DataFrame(
        {
            "Send-out": eu["Send-out GWh/d"],
            "30d avg": eu["Send-out GWh/d"].rolling(30).mean(),
        }
    )
    first = summary.iloc[0]
    return [
        st.heading("LNG Send-Out", "GIE ALSI, regasification terminals"),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 90)
        ),
        *_chart_or_note(
            st.multi_panel_chart(
                [
                    {"title": "EU LNG send-out (GWh/d)", "df": frame, "kind": "line"},
                    {
                        "title": "EU tank fill (%)",
                        "df": eu[["Fill %"]],
                        "kind": "line",
                        "colors": [cfg.TEAL],
                    },
                ]
            ),
            "LngEU.png",
            height=460,
        ),
        *st.bullets(
            [
                f"{first['Region']} send-out is {first['Send-out GWh/d']:,.0f} GWh/d, "
                f"{first['Send-out GWh/d'] / first['30d avg'] - 1:+.0%} versus the 30-day average, at "
                f"{first['Utilisation %']:.0f}% of reference send-out capacity (DTRS).",
                f"The latest 7-day average was {sendout_7d:,.0f} GWh/d versus {sendout_prev7d:,.0f} GWh/d in the preceding week "
                f"({sendout_7d - sendout_prev7d:+,.0f} GWh/d). Rising send-out can ease storage withdrawals, subject to demand and pipeline supply.",
            ]
        ),
        st.source_note(
            "Gas Infrastructure Europe, ALSI. Utilisation = send-out / declared total reference send-out."
        ),
    ]


def section_power_outlook(win: Window) -> List:
    """Seven-day weather-driven outlook for German wind, solar and temperature (Open-Meteo).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    hourly = WEATHER.get_renewable_outlook()
    daily = WEATHER.get_daily_outlook(hourly)
    future = hourly[hourly["Time"] >= pd.Timestamp.now().normalize()].set_index("Time")
    fig = st.multi_panel_chart(
        [
            {
                "title": "Wind generation (GW, indicative)",
                "df": future[["Wind GW"]],
                "kind": "line",
                "colors": [cfg.TEAL],
            },
            {
                "title": "Solar generation (GW, indicative)",
                "df": future[["Solar GW"]],
                "kind": "line",
                "colors": [cfg.THEME["solar"]],
            },
            {
                "title": "Temperature (C, demand-weighted)",
                "df": future[["Temperature C"]],
                "kind": "line",
                "colors": [cfg.NAVY],
            },
        ]
    )
    shown = _fmt_cols(
        daily,
        {
            "Wind GWh": "{:,.0f}",
            "Wind avg GW": "{:.1f}",
            "Solar GWh": "{:,.0f}",
            "Temperature C": "{:.1f}",
            "Heating degree days": "{:.1f}",
        },
    )
    hi, lo, cold = (
        daily.loc[daily["Wind GWh"].idxmax()],
        daily.loc[daily["Wind GWh"].idxmin()],
        daily.loc[daily["Temperature C"].idxmin()],
    )
    lines = [
        f"<b>Wind:</b> strongest {hi['Day']} ({hi['Wind avg GW']:.0f} GW average), weakest {lo['Day']} ({lo['Wind avg GW']:.0f} GW). "
        "Windy days weigh on base-load prices, calm days lift residual load and gas burn.",
        f"<b>Temperature:</b> average {daily['Temperature C'].mean():.1f} C, coldest {cold['Day']} ({cold['Temperature C']:.1f} C); "
        f"{daily['Heating degree days'].sum():.0f} heating degree days over the period support gas and power demand.",
    ]
    try:
        official = POWER.get_power_outlook()
        today = official[
            official["Time"].dt.normalize() == official["Time"].dt.normalize().min()
        ]
        lines.append(
            f"<b>Energy-Charts forecast for today:</b> wind average {today['Wind'].mean():.1f} GW, solar peak {today['Solar'].max():.1f} GW "
            "(the only day the platform publishes)."
        )
    except Exception as exc:  # noqa: BLE001 - optional cross-check
        logger.info("Energy-Charts forecast not available: %s", exc)
    return [
        st.heading("Power: Renewables & Weather Outlook", "Next seven days, Germany"),
        *_chart_or_note(fig, "PowerOutlook.png", height=620),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 80)
        ),
        Spacer(1, 4),
        *st.bullets(lines),
        st.source_note(
            "Open-Meteo forecast (100 m wind, solar radiation, temperature) at eight regions, converted with a generic turbine curve and a "
            "PV performance ratio; capacity assumptions in config (WIND_CAPACITY_GW, SOLAR_CAPACITY_GW). Indicative, calibrated against "
            "Energy-Charts actuals, not an official forecast."
        ),
    ]


def section_entsoe_zones(win: Window) -> List:
    """Day-ahead prices of neighbouring bidding zones and spreads to Germany (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    wide = ENTSOE.get_zone_price_comparison()
    home = cfg.ENTSOE_HOME_ZONE
    daily = wide.resample("D").mean().round(1)
    daily.insert(0, "Day", daily.index.strftime("%a %d.%m."))
    last = wide[wide.index.normalize() == wide.index.normalize().max()]
    long = last.reset_index(names="Time").melt(
        id_vars="Time", var_name="Zone", value_name="EUR/MWh"
    )
    long["Hour"] = long["Time"].dt.hour
    fig = st.line_chart(
        long, "Hour", "EUR/MWh", "Zone", end_labels=False, title_y="EUR/MWh"
    )
    spreads = (
        (daily.drop(columns="Day").sub(daily[home], axis=0).drop(columns=home))
        .iloc[-1]
        .round(1)
    )
    return [
        st.heading(
            "Power: Cross-Border Day-Ahead",
            f"Base price by bidding zone, EUR/MWh; latest day {last.index[0]:%d.%m.}",
        ),
        st.build_table(
            daily.reset_index(drop=True),
            st.table_style_eurex_events,
            col_widths=_equal_widths(daily, 80),
        ),
        *_chart_or_note(fig, "EntsoeZones.png"),
        *st.bullets(
            [
                "<b>Spread to "
                + home
                + " (latest day):</b> "
                + ", ".join(f"{z} {v:+.1f}" for z, v in spreads.items())
                + " EUR/MWh."
            ]
        ),
        st.source_note("ENTSO-E Transparency Platform, day-ahead prices."),
    ]


def section_entsoe_forecasts(win: Window) -> List:
    """Load, wind and solar day-ahead forecasts and the implied residual load for Germany (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    load = (
        ENTSOE.get_load_forecast().set_index("Time")["Forecast MW"].resample("h").mean()
        / 1000
    )
    ws = ENTSOE.get_wind_solar_forecast().set_index("Time")
    frame = pd.DataFrame(
        {"Load": load, "Wind": ws["Wind"] / 1000, "Solar": ws["Solar"] / 1000}
    ).dropna()
    frame["Residual load"] = frame["Load"] - frame["Wind"] - frame["Solar"]
    fig = st.multi_panel_chart(
        [
            {
                "title": "Load forecast (GW)",
                "df": frame[["Load"]],
                "kind": "line",
                "colors": [cfg.NAVY],
            },
            {
                "title": "Wind and solar forecast (GW)",
                "df": frame[["Wind", "Solar"]],
                "kind": "line",
                "colors": [cfg.TEAL, cfg.THEME["solar"]],
            },
            {
                "title": "Residual load (GW)",
                "df": frame[["Residual load"]],
                "kind": "line",
                "colors": [cfg.BRAND_COLOR],
            },
        ]
    )
    peak = frame["Residual load"].idxmax()
    return [
        st.heading("Power: TSO Forecasts", "Germany, ENTSO-E day-ahead forecasts"),
        *_chart_or_note(fig, "EntsoeForecasts.png", height=620),
        *st.bullets(
            [
                f"Residual load peaks at {frame['Residual load'].max():.1f} GW on {peak:%a %d.%m. %H:%M}; "
                f"minimum {frame['Residual load'].min():.1f} GW. Residual load = load minus wind and solar and drives the thermal price setting."
            ]
        ),
        st.source_note(
            "ENTSO-E Transparency Platform (load forecast A65, wind and solar forecast A69)."
        ),
    ]


def section_eq_forecasts(win: Window) -> List:
    """Energy Quantified forecasts (wind, solar, consumption) as panels, plus residual load if all three exist.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    fc = EQ.get_forecast_table().set_index("Time")
    fc = fc[fc.index >= pd.Timestamp.now().normalize()].resample("h").mean() / 1000
    panels = [{"title": f"{c} (GW)", "df": fc[[c]], "kind": "line"} for c in fc.columns]
    if {"DE wind power", "DE solar power", "DE consumption"} <= set(fc.columns):
        fc["Residual load"] = (
            fc["DE consumption"] - fc["DE wind power"] - fc["DE solar power"]
        )
        panels.append(
            {
                "title": "Residual load (GW)",
                "df": fc[["Residual load"]],
                "kind": "line",
                "colors": [cfg.BRAND_COLOR],
            }
        )
    output: List = [
        st.heading(
            "Power: Energy Quantified Forecasts", "Latest forecast run, Germany"
        ),
        *_chart_or_note(
            st.multi_panel_chart(panels),
            "EqForecasts.png",
            height=180 * len(panels) + 80,
        ),
    ]
    try:
        _, revisions = EQ.get_forecast_revisions(days=cfg.FORECAST_REVISION_DAYS)
        if not revisions.empty:
            shown_rev = revisions.copy()
            shown_rev["Latest issued"] = pd.to_datetime(shown_rev["Latest issued"]).dt.strftime("%d %b %H:%M")
            shown_rev["Previous issued"] = pd.to_datetime(shown_rev["Previous issued"]).dt.strftime("%d %b %H:%M")
            shown_rev = _fmt_cols(
                shown_rev,
                {
                    "Revision avg GW": "{:+.2f}",
                    "Revision sum GWh": "{:+,.0f}",
                    "Revision max abs GW": "{:.2f}",
                },
            )
            output += [
                Spacer(1, 6),
                st.note(
                    "<b>Run-to-run revisions</b> (latest minus previous 'ec' instance, "
                    f"next {cfg.FORECAST_REVISION_DAYS} days; residual = load − wind − solar)"
                ),
                st.build_table(
                    shown_rev,
                    st.table_style_eurex_events,
                    col_widths=_equal_widths(shown_rev, 80),
                ),
            ]
    except Exception as exc:  # noqa: BLE001 - revision context is optional
        logger.info("Forecast revisions skipped: %s", exc)
    return output + [st.source_note("Energy Quantified. Values in MWh/h shown as GW.") ]


def _accuracy_summary(
    frame: pd.DataFrame, pairs: Dict[str, Tuple[str, str]], unit_div: float = 1000.0
) -> pd.DataFrame:
    """Daily forecast-vs-actual table in GWh: pairs maps a label to (forecast column, actual column).

    Args:
        frame (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
        pairs (Dict[str, Tuple[str, str]]): Value used to control or describe pairs for this operation.
        unit_div (float, optional): Value used to control or describe unit div for this operation. Defaults to 1000.0.

    Returns:
        pd.DataFrame: DataFrame containing the values and columns described above.
    """
    daily = frame.resample("D").sum(min_count=1) / unit_div
    rows = pd.DataFrame({"Day": daily.index.strftime("%a %d.%m.")}, index=daily.index)
    for label, (fc, act) in pairs.items():
        rows[f"{label} fc"] = daily[fc].round(0)
        rows[f"{label} act"] = daily[act].round(0)
        rows[f"{label} err %"] = (100 * (daily[fc] - daily[act]) / daily[act]).round(1)
    return rows.dropna(how="all", subset=[c for c in rows if c != "Day"]).reset_index(
        drop=True
    )


def section_entsoe_accuracy(win: Window) -> List:
    """Day-ahead wind and solar forecast versus actual generation in Germany (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    err = ENTSOE.get_forecast_error()
    err = err.dropna(subset=["Wind fc", "Wind act"])
    table = _accuracy_summary(
        err,
        {"Wind": ("Wind fc", "Wind act"), "Solar": ("Solar fc", "Solar act")},
        1000.0,
    )
    shown = _fmt_cols(
        table,
        {
            c: "{:+.1f}" if "err" in c else "{:,.0f}"
            for c in table.columns
            if c != "Day"
        },
    )
    gw = err / 1000
    mae = (gw["Wind fc"] - gw["Wind act"]).abs().mean()
    wind_abs = (gw["Wind fc"] - gw["Wind act"]).abs()
    solar_abs = (gw["Solar fc"] - gw["Solar act"]).abs().dropna()
    bias = (gw["Wind fc"] - gw["Wind act"]).mean()
    worst = (gw["Wind fc"] - gw["Wind act"]).abs().idxmax()
    return [
        st.heading(
            "Power: Forecast Accuracy",
            "Germany, day-ahead forecast vs actual generation (GWh per day)",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 70)
        ),
        *_chart_or_note(
            st.multi_panel_chart(
                [
                    {
                        "title": "Wind (GW): forecast vs actual",
                        "df": gw[["Wind fc", "Wind act"]],
                        "kind": "line",
                        "colors": [cfg.THEME["neutral_light"], cfg.TEAL],
                    },
                    {
                        "title": "Solar (GW): forecast vs actual",
                        "df": gw[["Solar fc", "Solar act"]],
                        "kind": "line",
                        "colors": [cfg.THEME["neutral_light"], cfg.THEME["solar"]],
                    },
                ]
            ),
            "EntsoeAccuracy.png",
            height=460,
        ),
        *st.bullets(
            [
                f"Wind forecast error: mean absolute {mae:.1f} GW, bias {bias:+.1f} GW (positive = forecast too high); "
                f"largest hourly miss {abs(gw.loc[worst, 'Wind fc'] - gw.loc[worst, 'Wind act']):.1f} GW on {worst:%a %d.%m. %H:%M}. "
                "A persistent bias moves intraday and imbalance prices.",
                f"Historical 90th-percentile absolute error: wind {wind_abs.quantile(0.9):.1f} GW, "
                f"solar {solar_abs.quantile(0.9):.1f} GW. Treat this as an empirical uncertainty range, not a confidence interval for the next forecast.",
            ]
        ),
        st.source_note(
            "ENTSO-E Transparency Platform (A69 forecast, A75 actual generation per type)."
        ),
    ]


def section_entsoe_flows(win: Window) -> List:
    """Physical cross-border flows of the home bidding zone (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    flows = ENTSOE.get_crossborder_flows()
    last_day = flows[flows.index >= flows.index.max() - pd.Timedelta(hours=23)]
    table = pd.DataFrame(
        {
            "Border": [
                f"{cfg.ENTSOE_HOME_ZONE} / {c}" for c in flows.columns if c != "Net"
            ]
            + ["Net position"],
            "Last 24h avg MW": [last_day[c].mean() for c in flows.columns if c != "Net"]
            + [last_day["Net"].mean()],
            "3-day avg MW": [flows[c].mean() for c in flows.columns if c != "Net"]
            + [flows["Net"].mean()],
        }
    )
    table["Direction"] = np.where(table["Last 24h avg MW"] >= 0, "import", "export")
    shown = _fmt_cols(
        table, {"Last 24h avg MW": "{:+,.0f}", "3-day avg MW": "{:+,.0f}"}
    )
    gw = flows / 1000
    top = (
        table.iloc[:-1]
        .reindex(
            table.iloc[:-1]["Last 24h avg MW"].abs().sort_values(ascending=False).index
        )
        .iloc[0]
    )
    return [
        st.heading(
            "Power: Cross-Border Flows",
            f"{cfg.ENTSOE_HOME_ZONE}, physical flows, positive = import",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 130)
        ),
        *_chart_or_note(
            st.multi_panel_chart(
                [
                    {
                        "title": "Net import (+) / export (-) (GW)",
                        "df": gw[["Net"]],
                        "kind": "bar",
                    },
                    {
                        "title": "Flow by border (GW)",
                        "df": gw.drop(columns="Net"),
                        "kind": "line",
                    },
                ]
            ),
            "EntsoeFlows.png",
            height=500,
        ),
        *st.bullets(
            [
                f"Net position last 24h: {last_day['Net'].mean() / 1000:+.1f} GW on average "
                f"({'importer' if last_day['Net'].mean() >= 0 else 'exporter'}); largest border flow is "
                f"{top['Border']} at {top['Last 24h avg MW']:+,.0f} MW."
            ]
        ),
        st.source_note(
            "ENTSO-E Transparency Platform (A11 physical flows, aggregated to hours)."
        ),
    ]


def section_entsoe_imbalance(win: Window) -> List:
    """Imbalance settlement price against the day-ahead price (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    imb = ENTSOE.get_imbalance_prices().set_index("Time")["Imbalance"]
    da = ENTSOE.get_day_ahead_prices(days_back=2, days_ahead=0).set_index("Time")[
        "Price"
    ]
    frame = pd.DataFrame(
        {"Day-ahead": da.resample("h").mean(), "Imbalance": imb.resample("h").mean()}
    ).dropna()
    gap = frame["Imbalance"] - frame["Day-ahead"]
    return [
        st.heading(
            "Power: Imbalance vs Day-Ahead",
            f"{cfg.ENTSOE_HOME_ZONE}, hourly means, EUR/MWh",
        ),
        *_chart_or_note(
            st.multi_panel_chart(
                [
                    {
                        "title": "Day-ahead vs imbalance price (EUR/MWh)",
                        "df": frame,
                        "kind": "line",
                        "colors": [cfg.NAVY, cfg.BRAND_COLOR],
                    },
                    {
                        "title": "Imbalance minus day-ahead (EUR/MWh)",
                        "df": gap.to_frame("Gap"),
                        "kind": "bar",
                    },
                ]
            ),
            "EntsoeImbalance.png",
            height=480,
        ),
        *st.bullets(
            [
                f"Average imbalance premium {gap.mean():+.1f} EUR/MWh; widest gap {gap.abs().max():.0f} EUR/MWh at "
                f"{gap.abs().idxmax():%a %d.%m. %H:%M}. Large positive gaps show a short system, negative gaps a long one."
            ]
        ),
        st.source_note(
            "ENTSO-E Transparency Platform (A85 imbalance prices, A44 day-ahead prices)."
        ),
    ]


def section_entsoe_outages(win: Window) -> List:
    """Large generation outages in the home zone for the coming days (ENTSO-E, API key).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out = ENTSOE.get_outages().head(15)
    table = pd.DataFrame(
        {
            "Unit": out["Unit"].map(lambda v: truncate(v, 34)),
            "Type": out["Type"],
            "Unavailable MW": out["Unavailable MW"],
            "From": out["Start"].dt.strftime("%d.%m. %H:%M"),
            "To": out["End"].dt.strftime("%d.%m. %H:%M"),
            "Kind": np.where(out["Planned"], "planned", "unplanned"),
        }
    )
    shown = _fmt_cols(table, {"Unavailable MW": "{:,.0f}"})
    by_type = out.groupby("Type")["Unavailable MW"].sum().sort_values(ascending=False)
    return [
        st.heading(
            "Power: Generation Outages",
            f"{cfg.ENTSOE_HOME_ZONE}, units of at least {cfg.ENTSOE_OUTAGE_MIN_MW} MW",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 160)
        ),
        *st.bullets(
            [
                "<b>Unavailable capacity by fuel (listed units):</b> "
                + ", ".join(f"{t} {v:,.0f} MW" for t, v in by_type.items())
                + f". {int((~out['Planned']).sum())} of {len(out)} listed units are unplanned."
            ]
        ),
        st.source_note(
            "ENTSO-E Transparency Platform, TR 15.1.A&B&C&D (A77 production and A80 generation unit unavailability)."
        ),
    ]


def section_rebase_grid(win: Window) -> List:
    """Analyse recent German grid price and balance conditions from Rebase Grid observations.

    Args:
        win (Window): Report-window dictionary containing newsletter dates.

    Returns:
        List: Price and residual-load charts, latest observations, freshness notes, and source attribution.
    """
    hourly = REBASE.get_german_power().sort_values("Time")
    if hourly.empty:
        raise RuntimeError("Rebase Grid returned no German power observations")
    panels = []
    if "Day-ahead price" in hourly:
        price = hourly.set_index("Time")[["Day-ahead price"]].dropna()
        if not price.empty:
            panels.append(
                {
                    "title": "German day-ahead price (EUR/MWh)",
                    "df": price,
                    "kind": "line",
                }
            )
    if {"Load", "Wind onshore", "Solar"}.issubset(hourly.columns):
        hourly["Residual load"] = (
            hourly["Load"] - hourly["Wind onshore"] - hourly["Solar"]
        )
        balance = hourly.set_index("Time")[
            ["Load", "Wind onshore", "Solar", "Residual load"]
        ].dropna(how="all")
        panels.append(
            {
                "title": "Load and simplified residual load (MW)",
                "df": balance,
                "kind": "line",
            }
        )
    latest_rows = []
    for column in ["Day-ahead price", "Load", "Wind onshore", "Solar", "Residual load"]:
        if column not in hourly:
            continue
        valid = hourly[["Time", column]].dropna(subset=[column])
        if valid.empty:
            continue
        latest = valid.iloc[-1]
        unit = "EUR/MWh" if column == "Day-ahead price" else "MW"
        latest_rows.append(
            {
                "Series": column,
                "Last update (Berlin)": latest["Time"].strftime("%d %b %H:%M"),
                "Latest": latest[column],
                "Unit": unit,
            }
        )
    shown = _fmt_cols(pd.DataFrame(latest_rows), {"Latest": "{:,.1f}"})
    notes = [
        "Last-update timestamps are shown separately for each returned series; values may not align to the same hour."
    ]
    if "Residual load" in hourly and "Day-ahead price" in hourly:
        valid = hourly[["Residual load", "Day-ahead price"]].dropna()
        if len(valid) >= 3:
            corr = valid.corr().iloc[0, 1]
            notes.append(
                f"Price / simplified residual-load correlation across returned observations: {corr:+.2f}."
            )
    return [
        st.heading(
            "Power: Grid Balance & Data Freshness",
            "Recent German system balance and day-ahead prices",
        ),
        *(
            _chart_or_note(
                st.multi_panel_chart(panels),
                "RebaseGrid.png",
                height=190 * len(panels) + 70,
            )
            if panels
            else [st.note("No chartable Rebase series were returned.")]
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 110)
        ),
        *st.bullets(notes),
        st.note(
            "Residual load is total load minus wind onshore and solar; it is a simplified system-balance proxy, not a dispatch or balancing-price model."
        ),
        st.source_note(
            "Rebase Grid API; provider is requested as ENTSO-E and timestamps are displayed in Europe/Berlin."
        ),
    ]


def section_eq_accuracy(win: Window) -> List:
    """Day-ahead forecast versus actual for the Energy Quantified curves that exist in both groups.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    acc = EQ.get_forecast_accuracy().set_index("Time")
    labels = [
        c[:-3]
        for c in acc.columns
        if c.endswith(" fc") and f"{c[:-3]} act" in acc.columns
    ]
    panels = [
        {
            "title": f"{l} (GW): forecast vs actual",
            "df": acc[[f"{l} fc", f"{l} act"]] / 1000,
            "kind": "line",
            "colors": [cfg.THEME["neutral_light"], cfg.NAVY],
        }
        for l in labels
    ]
    pairs = {l: (f"{l} fc", f"{l} act") for l in labels}
    table = _accuracy_summary(acc, pairs, 1000.0)
    shown = _fmt_cols(
        table,
        {
            c: "{:+.1f}" if "err" in c else "{:,.0f}"
            for c in table.columns
            if c != "Day"
        },
    )
    shown.columns = [
        str(c).replace(" power", "").replace(" consumption", " load").replace("DE ", "")
        for c in shown.columns
    ]
    bullets = []
    for l in labels:
        diff = (acc[f"{l} fc"] - acc[f"{l} act"]) / 1000
        bullets.append(
            f"{l}: mean absolute error {diff.abs().mean():.1f} GW, bias {diff.mean():+.1f} GW."
        )
    return [
        st.heading(
            "Power: Model Accuracy",
            f"Energy Quantified day-ahead forecast ({cfg.EQ_FORECAST_TAG}) vs actual",
        ),
        st.build_table(
            shown.tail(10),
            st.table_style_eurex_events,
            col_widths=_equal_widths(shown, 70),
        ),
        *_chart_or_note(
            st.multi_panel_chart(panels),
            "EqAccuracy.png",
            height=200 * len(panels) + 80,
        ),
        *st.bullets(bullets),
        st.source_note(
            "Energy Quantified; day-ahead forecast = latest run issued before 12:00 the day before."
        ),
    ]


def section_forecast_surprise(win: Window) -> List:
    """Relate realized German net-load forecast misses to hourly EPEX day-ahead prices.

    Args:
        win (Window): Report-window dictionary with the issue date and reporting dates.

    Returns:
        List: Flowables with surprise-bucket price comparisons, a scatter chart, and methodology notes.
    """
    accuracy = EQ.get_forecast_accuracy(days_back=30).set_index("Time").sort_index()
    required = [
        "DE consumption fc",
        "DE consumption act",
        "DE wind power fc",
        "DE wind power act",
        "DE solar power fc",
        "DE solar power act",
    ]
    missing = [column for column in required if column not in accuracy]
    if missing:
        raise RuntimeError(
            f"Energy Quantified forecast response is missing: {', '.join(missing)}"
        )

    # Forecast/actual curves may be quarter-hourly; compare like-for-like hourly means.
    hourly = accuracy[required].resample("h").mean()
    hourly["Net-load surprise (GW)"] = (
        (hourly["DE consumption act"] - hourly["DE consumption fc"])
        - (hourly["DE wind power act"] - hourly["DE wind power fc"])
        - (hourly["DE solar power act"] - hourly["DE solar power fc"])
    ) / 1000.0
    spot = EQ.get_epex_spot_history(days_back=35).set_index("Time")["EPEX Spot"]
    spot = spot.sort_index().resample("h").mean().rename("EPEX Spot (€/MWh)")
    sample = hourly[["Net-load surprise (GW)"]].join(spot, how="inner").dropna()
    if len(sample) < 24:
        raise RuntimeError(
            "Fewer than 24 hourly forecast-surprise and EPEX price observations overlap."
        )

    if sample["Net-load surprise (GW)"].nunique() < 2:
        sample["Surprise bucket"] = 1
    else:
        sample["Surprise bucket"] = (
            pd.qcut(sample["Net-load surprise (GW)"], q=5, duplicates="drop").cat.codes
            + 1
        )
    bucket = (
        sample.groupby("Surprise bucket", observed=True)
        .agg(
            Hours=("EPEX Spot (€/MWh)", "size"),
            Surprise=("Net-load surprise (GW)", "mean"),
            Price=("EPEX Spot (€/MWh)", "mean"),
        )
        .reset_index()
    )
    low_bucket_price = bucket["Price"].iloc[0]
    bucket["Price change vs low"] = bucket["Price"] - low_bucket_price
    bucket["Surprise bucket"] = bucket["Surprise bucket"].map(
        lambda value: f"Q{value} (low → high)"
    )
    shown = _fmt_cols(
        bucket.rename(
            columns={
                "Surprise": "Mean net-load miss (GW)",
                "Price": "Mean price (€/MWh)",
                "Price change vs low": "Δ vs Q1 (€/MWh)",
            }
        ),
        {
            "Mean net-load miss (GW)": "{:+.2f}",
            "Mean price (€/MWh)": "{:,.1f}",
            "Δ vs Q1 (€/MWh)": "{:+.1f}",
        },
    )
    slope, intercept = (
        np.polyfit(sample["Net-load surprise (GW)"], sample["EPEX Spot (€/MWh)"], 1)
        if sample["Net-load surprise (GW)"].nunique() > 1
        else (float("nan"), sample["EPEX Spot (€/MWh)"].mean())
    )
    correlation = sample["Net-load surprise (GW)"].corr(sample["EPEX Spot (€/MWh)"])
    x = np.linspace(
        sample["Net-load surprise (GW)"].min(),
        sample["Net-load surprise (GW)"].max(),
        100,
    )
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=sample["Net-load surprise (GW)"],
            y=sample["EPEX Spot (€/MWh)"],
            mode="markers",
            name="Hourly observations",
            marker={"color": cfg.TEAL, "size": 5, "opacity": 0.35},
        )
    )
    if pd.notna(slope):
        fig.add_trace(
            go.Scatter(
                x=x,
                y=intercept + slope * x,
                mode="lines",
                name="Linear fit",
                line={"color": cfg.NAVY, "width": 2},
            )
        )
    fig.update_layout(
        template="plotly_white",
        height=330,
        title=f"Net-load surprise vs EPEX price · r = {correlation:+.2f} · {len(sample):,} hourly observations",
        xaxis_title="Realized net-load miss (GW; positive = tighter than forecast)",
        yaxis_title="EPEX day-ahead price (€/MWh)",
        margin={"t": 55, "b": 55, "l": 65, "r": 20},
    )
    return [
        st.heading(
            "Power: Forecast Surprise & Price Impact",
            "German realized net-load forecast miss versus hourly EPEX day-ahead prices · trailing 30 days",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 110)
        ),
        *_chart_or_note(fig, "ForecastSurprisePriceImpact.png", height=330),
        st.note(
            f"Across the matched hours, a +1 GW net-load miss is associated with about {slope:+.1f} €/MWh in the fitted line (correlation {correlation:+.2f}). Positive surprise means demand exceeded forecast and/or wind and solar generation fell short. This is a contemporaneous association in the sample, not a causal or out-of-sample price forecast."
        ),
        st.source_note(
            "Energy Quantified day-ahead wind, solar and consumption forecast/actual curves and German EPEX spot prices; values aligned to hourly means."
        ),
    ]


def section_eq_futures(win: Window) -> List:
    """Exchange futures via Energy Quantified: forward strip of the first curve plus front-month history of all curves.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out: List = [
        st.heading(
            "Gas & Carbon Futures",
            "Settlement prices, exchange data via Energy Quantified",
        )
    ]
    panels, forward = [], None
    for label, curve in cfg.EQ_OHLC_CURVES.items():
        try:
            hist = EQ.get_front_month(curve).set_index("Time")["Settlement"]
            panels.append(
                {
                    "title": f"{label}: front month, last 90 days",
                    "df": hist.to_frame(label),
                    "kind": "line",
                }
            )
            if forward is None:
                forward = (label, EQ.get_forward_curve(curve))
        except MissingApiKey:
            raise
        except Exception as exc:  # noqa: BLE001 - one curve may be outside the subscription
            logger.warning("Futures curve '%s' skipped: %s", label, exc)
    if not panels:
        raise RuntimeError("no futures curve available for this key")
    if forward is not None:
        label, curve_df = forward
        parts = [
            curve_df[curve_df["Period"] == p].head(n)
            for p, n in cfg.EQ_FORWARD_STRIP.items()
        ]
        strip = pd.concat(parts).reset_index(drop=True)
        base = strip["Settlement"].iloc[0]
        strip["vs first %"] = 100 * (strip["Settlement"] / base - 1) if base else np.nan
        strip = strip[["Contract", "Period", "Settlement", "vs first %"]]
        shown = _fmt_cols(strip, {"Settlement": "{:,.2f}", "vs first %": "{:+.1f}%"})
        out += [
            st.note(f"<b>{label}</b>: latest settlements by contract"),
            st.build_table(
                shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 90)
            ),
        ]
    out += _chart_or_note(
        st.multi_panel_chart(panels), "EqFutures.png", height=190 * len(panels) + 80
    )
    return out + [
        st.source_note(
            "Energy Quantified exchange settlement curves; availability depends on your subscription."
        )
    ]


def section_epex_spot(win: Window) -> List:
    """Show subscribed hourly German EPEX spot history and the latest delivery-day profile.

    Args:
        win (Window): Report-window dictionary containing newsletter dates.

    Returns:
        List: EPEX spot history chart, latest hourly table, commentary, and source note.
    """
    spot = EQ.get_epex_spot_history().dropna(subset=["EPEX Spot"]).sort_values("Time")
    if spot.empty:
        raise RuntimeError("Energy Quantified returned no EPEX spot prices")
    spot["Date"] = spot["Time"].dt.normalize()
    daily = spot.groupby("Date", as_index=False)["EPEX Spot"].mean()
    daily_history = daily.set_index("Date")[["EPEX Spot"]]
    chart = st.multi_panel_chart(
        [{"title": "Daily average (EUR/MWh)", "df": daily_history, "kind": "line"}]
    )
    latest_day = spot["Date"].max()
    latest = spot[spot["Date"] == latest_day].copy()
    latest["Hour"] = latest["Time"].dt.strftime("%H:%M")
    table = _fmt_cols(latest[["Hour", "EPEX Spot"]], {"EPEX Spot": "{:,.2f}"})
    prior_days = daily[daily["Date"] < latest_day]
    commentary = [
        f"Latest delivery day: average {latest['EPEX Spot'].mean():,.2f} EUR/MWh; range "
        f"{latest['EPEX Spot'].min():,.2f} to {latest['EPEX Spot'].max():,.2f}; "
        f"{int((latest['EPEX Spot'] < 0).sum())} negative-price hours."
    ]
    if not prior_days.empty:
        commentary.append(
            f"Daily average moved {latest['EPEX Spot'].mean() - prior_days.iloc[-1]['EPEX Spot']:+,.2f} EUR/MWh versus the prior available day."
        )
    return [
        st.heading(
            "EPEX Spot", "German day-ahead auction prices from Energy Quantified"
        ),
        *_chart_or_note(chart, "EqEpexSpotHistory.png"),
        st.build_table(
            table, st.table_style_eurex_events, col_widths=[st.CONTENT_WIDTH / 2] * 2
        ),
        *st.bullets(commentary),
        st.source_note(
            "Energy Quantified subscribed EPEX spot curve, hourly resolution."
        ),
    ]


def section_eex_settlements(win: Window) -> List:
    """Show EEX German Base and Peak settlement strips with their continuous front-month history.

    Args:
        win (Window): Report-window dictionary containing newsletter dates.

    Returns:
        List: Forward contract settlement tables, front-month history chart, and source note.
    """
    tables, panels, tenor_frames = [], [], []
    for label, curve in cfg.EQ_EEX_OHLC_CURVES.items():
        try:
            strip = EQ.get_forward_curve(curve)
            history = EQ.get_front_month(
                curve, days=90, period="month", front=1
            ).set_index("Time")["Settlement"]
        except MissingApiKey:
            raise
        except Exception as exc:  # noqa: BLE001 - handle each product independently
            logger.warning("EEX settlement curve '%s' skipped: %s", label, exc)
            continue
        panels.append(
            {
                "title": f"{label}: continuous front month (90 days)",
                "df": history.to_frame(label),
                "kind": "line",
            }
        )
        chosen = pd.concat(
            [
                strip[strip["Period"] == p].head(n)
                for p, n in cfg.EQ_FORWARD_STRIP.items()
            ],
            ignore_index=True,
        )
        if chosen.empty:
            continue
        tenor = chosen[["Contract", "Period", "Start", "Settlement"]].copy()
        tenor["Tenor"] = (
            tenor["Contract"].astype(str) + " · " + tenor["Period"].astype(str)
        )
        tenor["Product"] = label
        tenor_frames.append(tenor)
        near = strip.loc[strip["Period"] == "Month", "Settlement"]
        chosen["vs front month %"] = (
            100 * (chosen["Settlement"] / near.iloc[0] - 1)
            if not near.empty and near.iloc[0]
            else np.nan
        )
        shown = _fmt_cols(
            chosen[["Contract", "Period", "Settlement", "vs front month %"]],
            {"Settlement": "{:,.2f}", "vs front month %": "{:+.1f}%"},
        )
        tables += [
            st.note(
                f"<b>{label}</b>: latest available settlements by delivery contract"
            ),
            st.build_table(
                shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 90)
            ),
        ]
    if not panels:
        raise RuntimeError(
            "no configured EEX Base/Peak settlement curves are available for this key"
        )
    tenor_chart = None
    if tenor_frames:
        tenor_data = pd.concat(tenor_frames, ignore_index=True).sort_values("Start")
        tenor_chart = st.line_chart(
            tenor_data,
            "Tenor",
            "Settlement",
            "Product",
            markers=True,
            end_labels=False,
            title_y="EUR/MWh",
        )
        tenor_chart.update_xaxes(
            categoryorder="array",
            categoryarray=tenor_data["Tenor"].drop_duplicates().tolist(),
            title_text="Delivery tenor",
        )
    return [
        st.heading(
            "EEX Settlements",
            "German Base and Peak futures; current tenor curves and settlement history",
        ),
        *(
            _chart_or_note(tenor_chart, "EexTenorCurves.png", height=390)
            if tenor_chart is not None
            else []
        ),
        *tables,
        *_chart_or_note(
            st.multi_panel_chart(panels),
            "EqEexSettlementHistory.png",
            height=190 * len(panels) + 80,
        ),
        st.source_note(
            "Energy Quantified EEX OHLC curves; latest listed settlements and continuous front-month history."
        ),
    ]


def section_power_benchmarks(win: Window) -> List:
    """Compare EEX German Base and Peak front-month price proxies with EPEX spot context.

    Args:
        win (Window): Report-window dictionary containing newsletter dates.

    Returns:
        List: Indexed return-history chart above the benchmark metrics table and methodology notes.
    """
    series = {}
    failures = []
    for label, curve in cfg.EQ_EEX_OHLC_CURVES.items():
        try:
            history = EQ.get_front_month(
                curve, days=cfg.EQ_POWER_BENCHMARK_DAYS, period="month", front=1
            )
            series[label] = (
                history.set_index("Time")["Settlement"].dropna().sort_index()
            )
        except MissingApiKey:
            raise
        except Exception as exc:  # noqa: BLE001 - retain usable benchmark series
            logger.warning("Power benchmark '%s' unavailable: %s", label, exc)
            failures.append(label)
    try:
        spot = EQ.get_epex_spot_history(days_back=cfg.EQ_POWER_BENCHMARK_DAYS)
        if not spot.empty:
            spot = spot.dropna(subset=["EPEX Spot"]).copy()
            spot["Date"] = spot["Time"].dt.normalize()
            series["EPEX spot daily average"] = spot.groupby("Date")["EPEX Spot"].mean()
    except MissingApiKey:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("EPEX benchmark comparator unavailable: %s", exc)
        failures.append("EPEX spot")
    if not series:
        raise RuntimeError("no EEX or EPEX history available for power benchmarks")

    price = pd.concat(series, axis=1).sort_index()
    price.index = pd.to_datetime(price.index)
    if price.index.tz is not None:
        price.index = price.index.tz_localize(None)
    price.index = price.index.normalize()
    price = price.groupby(level=0).last().sort_index().dropna(how="all")
    indexed = pd.DataFrame(index=price.index)
    for name in price:
        values = price[name].dropna()
        if len(values) > 1 and (values > 0).all():
            indexed[name] = values / values.iloc[0] * 100

    chart_title = "Indexed price (first close = 100)"
    if indexed.empty:
        indexed = price.subtract(
            price.apply(lambda column: column.dropna().iloc[0], axis=0), axis="columns"
        )
        chart_title = "Cumulative price change (EUR/MWh)"
    chart = st.line_chart(
        indexed.reset_index(names="Date").melt(
            "Date", var_name="Benchmark", value_name="Index"
        ),
        "Date",
        "Index",
        "Benchmark",
        end_labels=True,
        title_y=chart_title,
    )
    latest = price.dropna(how="all").index.max()
    periods = {
        "1M": latest - pd.DateOffset(months=1),
        "YTD": pd.Timestamp(latest.year, 1, 1),
        "1Y": latest - pd.DateOffset(years=1),
    }
    rows = []
    for name in price:
        values = price[name].dropna().sort_index()

        def period_return(start: pd.Timestamp) -> float:
            """Return close-to-close percentage change for the requested period when both prices are positive.

            Args:
                start (pd.Timestamp): Inclusive beginning of the requested date or time range.

            Returns:
                float: float: Result described above.
            """
            before, after = values[values.index < start], values[values.index >= start]
            if (
                before.empty
                or after.empty
                or before.iloc[-1] <= 0
                or after.iloc[-1] <= 0
            ):
                return np.nan
            return after.iloc[-1] / before.iloc[-1] - 1

        returns = values.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
        vol = returns.tail(90).std() * np.sqrt(252) if len(returns) > 1 else np.nan
        max_dd = np.nan
        if len(values) > 1 and (values > 0).all():
            wealth = values / values.iloc[0]
            max_dd = (wealth / wealth.cummax() - 1).min()
        rows.append(
            {
                "Benchmark": name,
                **{period: period_return(start) for period, start in periods.items()},
                "90d vol.": vol,
                "Max DD": max_dd,
                "Latest (€/MWh)": values.iloc[-1],
            }
        )
    table = pd.DataFrame(rows)
    shown = table.copy()
    for col in ["1M", "YTD", "1Y", "90d vol.", "Max DD"]:
        shown[col] = shown[col].map(lambda v: f"{v:+.1%}" if pd.notna(v) else "—")
    shown["Latest (€/MWh)"] = shown["Latest (€/MWh)"].map(
        lambda v: f"{v:,.2f}" if pd.notna(v) else "—"
    )
    notes = [
        "EEX figures use continuous front-month settlement changes; the available series does not simulate a specified roll schedule, collateral interest, or transaction costs.",
        "EPEX daily average is a spot-price comparator, not an investable futures return. Returns are omitted when a period starts at or crosses zero.",
        "The indexed chart omits a series if any observation in its available history is nonpositive; if all series are nonpositive it switches to cumulative EUR/MWh price changes.",
        "Use a delivery-shape-matched benchmark and realized trading P&L to judge an active strategy. This is a market reference only.",
    ]
    if failures:
        notes.append("Unavailable series omitted: " + ", ".join(failures) + ".")
    return [
        st.heading(
            "Power Trading Benchmarks",
            "German Base and Peak front-month futures, with EPEX spot context",
        ),
        *_chart_or_note(chart, "PowerTradingBenchmarks.png", height=390),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 110)
        ),
        st.note(
            "Price-return proxies, not fully collateralised total returns. Volatility is annualised from daily percentage changes; maximum drawdown uses each available series history."
        ),
        *st.bullets(notes),
        st.source_note(
            "Energy Quantified EEX OHLC settlement curves and subscribed German EPEX spot curve."
        ),
    ]


def section_economic_calendar(win: Window) -> List:
    """Upcoming macro releases from today through the daily horizon.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    cal = MACRO.get_economic_calendar(start_date=win["today"])
    if cal.empty:
        return [
            st.heading("Economic Calendar: Releases", "Upcoming macro events"),
            st.note(
                "No high or middle-importance releases returned for the reporting window."
            ),
            st.source_note("TradingView economic calendar."),
        ]
    cols = [c for c in cfg.ECON_CALENDAR_COLUMNS if c in cal.columns]
    pattern = r"\b(?:" + "|".join(cfg.ENERGY_EVENT_KEYWORDS) + r")\b"
    energy_rows = [
        i
        for i, t in enumerate(cal["Title"])
        if pd.Series([t]).str.contains(pattern, case=False, regex=True).iloc[0]
    ]
    risk_context = ""
    try:
        risk = MARKET.get_market_risk_table(cfg.ENERGY_FUTURES)
        if not risk.empty:
            top = risk.sort_values("Vol pctl").iloc[-1]
            risk_context = (
                f" Current energy volatility leader: {top['Instrument']} at the {top['Vol pctl']:.0f}th percentile "
                f"of its two-year realized-volatility range."
            )
    except Exception as exc:  # noqa: BLE001 - event table should survive a market-data outage
        logger.info("Calendar volatility context skipped: %s", exc)
    event_note = (
        f"{int((cal['Imp'] == '***').sum())} top-importance events, {len(energy_rows)} energy-relevant releases in the coming {cfg.COMING_DAYS} days."
        if not cal.empty
        else f"No high or middle-importance releases returned for the coming {cfg.COMING_DAYS} days."
    )
    return [
        st.heading(
            "Economic Calendar: Releases",
            "Importance: *** top, ** middle; times Europe/Berlin; shaded = energy-relevant",
        ),
        st.build_table(
            cal[cols],
            st.table_style_econ_releases,
            wrap_cols=["Title"],
            highlight_rows=energy_rows,
            col_widths=[w * inch for w in cfg.ECON_CALENDAR_COL_WIDTHS_INCH],
        ),
        st.note(event_note + risk_context),
        st.source_note("TradingView economic calendar."),
    ]


def section_performance(win: Window) -> List:
    """Asset class performance tables (one block per group in config).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out: List = [st.heading("Performance: Major Asset Classes")]
    for group in cfg.PERFORMANCE_GROUPS:
        if group is cfg.ENERGY_PERFORMANCE_GROUP:
            continue
        out += [
            st.build_performance_table(
                {t: MARKET.get_performance_table(d) for t, d in group.items()}
            ),
            Spacer(1, 10),
        ]
    # A cross-category equity ETF leaderboard complements the grouped overview
    # above. Rank by YTD performance and show the shorter horizons for context.
    equity_universes = [
        ("Region", cfg.YF_GLOBAL_STOCKS_DICT),
        ("Sector", cfg.YF_SECTORS_DICT),
        (
            "Style",
            {
                name: ticker
                for name, ticker in cfg.YF_SMART_BETA.items()
                if name not in {"Inflation", "Deflation"}
            },
        ),
        ("Factor", cfg.FACTOR_TICKERS),
    ]
    league_tickers: Dict[str, str] = {}
    seen_tickers = set()
    for category, instruments in equity_universes:
        for name, ticker in instruments.items():
            if ticker in seen_tickers:
                continue
            seen_tickers.add(ticker)
            league_tickers[f"{name} ({category})"] = ticker
    league = MARKET.get_performance_table(league_tickers).reset_index(names="ETF")
    if not league.empty:
        league = (
            league.sort_values("YtD %", ascending=False, na_position="last")
            .head(20)
            .copy()
        )
        league.insert(0, "Rank", range(1, len(league) + 1))
        league = league.rename(
            columns={
                "Ticker": "Symbol",
                "1-Day %": "1D",
                "7-Day %": "7D",
                "30-Day %": "30D",
                "YtD %": "YTD",
            }
        )
        league = league[["Rank", "ETF", "Symbol", "1D", "7D", "30D", "YTD"]]
        for column in ["1D", "7D", "30D", "YTD"]:
            league[column] = league[column].map(
                lambda value: f"{value:+.1f}%" if pd.notna(value) else "—"
            )
        out += [
            st.heading(
                "ETF League Table",
                "Top 20 equity ETFs by year-to-date return · adjusted-price performance",
            ),
            st.build_table(
                league,
                st.table_style_eurex_events,
                col_widths=_equal_widths(league, 0.40 * inch),
                wrap_cols=["ETF"],
            ),
            st.note(
                "Universe combines regional equity, sector, style and factor ETFs. Duplicate tickers are listed once; ETFs without a valid YTD return rank below available observations."
            ),
        ]
    return out + [st.source_note("Yahoo Finance (ETF proxies).")]


def section_factor_olympics(win: Window) -> List:
    """Rank long-only equity factor ETF proxies by YTD return and chart their historical performance.

    Args:
        win (Window): Report-window dictionary containing newsletter dates.

    Returns:
        List: Ranked factor return table and indexed adjusted-price history chart.
    """
    history, summary = MARKET.get_factor_olympics()
    if summary.empty or history.empty:
        return [
            st.heading("Factor Olympics"),
            st.note("No equity factor history is available."),
        ]
    shown = summary.copy()
    for column in [
        "1M",
        "3M",
        "YTD",
        "1Y",
        "3Y ann.",
        "5Y ann.",
        "Max DD",
        "Volatility",
    ]:
        if column in shown:
            shown[column] = shown[column].map(
                lambda v: f"{v:+.1%}" if pd.notna(v) else "—"
            )
    chart = st.line_chart(
        history,
        "Date",
        "Index",
        "Factor",
        end_labels=True,
        title_y="Adjusted-price index (first close = 100)",
    )
    return [
        st.heading(
            "Factor Olympics", "YTD leaders, with up to five years of return history"
        ),
        st.build_table(
            shown,
            st.table_style_eurex_events,
            col_widths=_equal_widths(shown, 110),
            wrap_cols=["Factor"],
        ),
        Spacer(1, 8),
        *_chart_or_note(chart, "FactorOlympics.png"),
        st.note(
            "Returns include ETF distributions through adjusted prices. Annualised columns are CAGRs; Max DD is peak-to-trough over available history."
        ),
        st.source_note(
            "Yahoo Finance ETF proxies: small cap IWM, large cap IVV, momentum MTUM, value VLUE, quality QUAL, low volatility USMV, profitability SPHQ; SPY is the broad-market comparator. Long-only proxies, not academic long-short factor portfolios."
        ),
    ]


def section_yield_curve(win: Window) -> List:
    """Euro-area yield curve chart (ECB), now vs 1M and 6M ago.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    _, plot = MACRO.get_ecb_yield_curve()
    fig = st.line_chart(
        plot,
        "Gov. Bond Maturity",
        "Gov. Bond Yield",
        "T Comp",
        cfg.CUSTOM_COLOR_MAP,
        markers=True,
        end_labels=False,
        title_y="Yield (%)",
    )
    return [
        st.heading("Yield Curve: Euro Area", "ECB AAA government spot curve"),
        *_chart_or_note(fig, "EuroYieldCurve.png"),
        st.source_note("ECB Data Portal."),
    ]


def section_ecb_stress(win: Window) -> List:
    """Chart the ECB's daily euro-area Composite Indicator of Systemic Stress.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: Flowables containing the current reading, recent change, and history chart.
    """
    history = MACRO.get_ecb_stress_indicator()
    ciss_source = history.attrs.get("data_source", "ECB Data Portal")
    recent = history.tail(260).copy()
    latest = history.iloc[-1]
    prior = history[history["Date"] <= latest["Date"] - pd.Timedelta(days=30)]
    month_change = (
        latest["CISS"] - prior.iloc[-1]["CISS"] if not prior.empty else float("nan")
    )
    percentile = (history.tail(260)["CISS"] <= latest["CISS"]).mean() * 100
    chart = recent.rename(columns={"CISS": "Systemic Stress"})
    fig = st.line_chart(
        chart, "Date", "Systemic Stress", None, end_labels=False, title_y="Index (0–1)"
    )
    summary = pd.DataFrame(
        [
            {
                "Latest date": latest["Date"].strftime("%d %b %Y"),
                "CISS": f"{latest['CISS']:.3f}",
                "1M change": f"{month_change:+.3f}"
                if pd.notna(month_change)
                else "n/a",
                "1Y percentile": f"{percentile:.0f}",
            }
        ]
    )
    return [
        st.heading(
            "ECB Systemic Stress (CISS)",
            "Daily euro-area financial-market stress indicator",
        ),
        *_chart_or_note(fig, "ECBSystemicStress.png"),
        st.build_table(summary, st.table_style_eurex_events),
        st.note(
            "Higher CISS readings indicate greater joint stress across financial intermediaries, money, equity, bond and FX markets. The percentile compares the latest reading with roughly one year of observations."
        ),
        st.source_note(
            f"{ciss_source}, New Composite Indicator of Systemic Stress (CISS), euro area, daily. Updated with the previous day's data."
        ),
    ]


def section_bund_futures(win: Window) -> List:
    """German curve: Bund / Schatz / Bobl futures (MarketWatch) or, by default, government bond ETF proxies (Yahoo).

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    if cfg.BUND_FUTURES_SOURCE == "marketwatch":
        data, labels = [], []
        for label, key in cfg.BUND_FUTURES_PLOT.items():
            data.append(
                MACRO.get_market_watch_data(
                    cfg.GER_FUTURES_DICT[key], "future", win["today"]
                )
            )
            labels.append(label)
        plot = prepare_futures_plot_data(data, labels)
        fig = st.line_chart(
            plot, "Date", "Futures Prices", "Futures", cfg.FUTURES_COLOR_MAP
        )
        return [st.heading("Fixed Income Futures: Germany")] + _chart_or_note(
            fig, "GerFuturesPrices.png"
        )
    rebased = MARKET.get_rebased_prices(cfg.BUND_PROXY_TICKERS, cfg.BUND_PROXY_DAYS)
    fig = st.line_chart(
        rebased, "Date", "Index", "Instrument", title_y="Index (start = 100)"
    )
    last = rebased.sort_values("Date").groupby("Instrument")["Index"].last() - 100
    summary = ", ".join(f"{k.split(' (')[0]} {v:+.1f}%" for k, v in last.items())
    return [
        st.heading(
            "German Government Bonds: Duration Proxies",
            f"Rebased to 100, last {cfg.BUND_PROXY_DAYS} days",
        ),
        *_chart_or_note(fig, "GerBondProxies.png"),
        *st.bullets(
            [
                f"Total return over the period: {summary}. Longer duration reacts more strongly to yield moves, so the spread between "
                "the lines shows curve steepening or flattening."
            ]
        ),
        st.source_note(
            "Yahoo Finance, iShares EUR government bond ETFs by maturity bucket. Eurex Bund / Schatz / Bobl futures are not "
            "available without a licensed feed (MarketWatch blocks automated access); set BUND_FUTURES_SOURCE to switch."
        ),
    ]


def section_credit(win: Window) -> List:
    """Sovereign ratings, curve formations and corporate credit spreads.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    spreads = _fmt_cols(
        MACRO.get_credit_spreads(),
        {
            "OAS (bp)": "{:,.0f}",
            "1W (bp)": "{:+.0f}",
            "1M (bp)": "{:+.0f}",
            "1Y percentile": "{:.0f}",
        },
    )
    return [
        st.heading(
            "Sovereign Credit Ratings", "Long-term foreign-currency ratings and outlook"
        ),
        st.build_table(MACRO.get_credit_ratings(), st.table_style_eurex_events),
        st.source_note(
            "Wikipedia rating lists (S&P, Fitch, Moody's); verify against the agencies before relying on them."
        ),
        st.heading(
            "Yield Curve Formations", "Spreads between maturities, basis points"
        ),
        st.build_table(MACRO.get_curve_formations(), st.table_style_eurex_events),
        st.source_note(
            "ECB AAA euro-area spot curve; US Treasury constant maturities (FRED). Normal above +10 bp, flat within +/-10 bp, inverted below -10 bp."
        ),
        st.heading(
            "Corporate Credit Spreads", "Option-adjusted spreads over government yields"
        ),
        st.build_table(
            spreads, st.table_style_eurex_events, col_widths=_equal_widths(spreads, 190)
        ),
        st.source_note(
            "ICE BofA indices via FRED. 1Y percentile: share of the last year's observations below the current spread."
        ),
    ]


def section_eurex_stats(win: Window) -> List:
    """Eurex deliverable bonds table and daily statistics chart.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    out: List = [st.heading("Eurex: Deliverable Bonds")]
    bonds = filter_deliverable_bonds(
        MACRO.get_eurex_deliverable_bonds(), cfg.EUREX_PRODUCTS
    )
    out.append(st.build_table(bonds.head(30), st.table_style_econ_releases))
    stats = MACRO.get_eurex_daily_stats()
    stats = stats[stats["Product group"].isin(cfg.EUREX_STATS_PRODUCT_GROUPS)]
    fig = st.bar_chart(
        stats, "Product group", "Total", "Category", cfg.EUREX_STATS_COLOR_MAP
    )
    return (
        out
        + [st.heading("Eurex: Daily Statistics")]
        + _chart_or_note(fig, "EurexDailyStats.png")
    )


def section_bond_issuance(win: Window) -> List:
    """Upcoming German federal securities auctions.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    cal = MACRO.get_german_bond_issuance()
    cal = cal[cal["Tender"] >= win["today"]].head(cfg.GER_ISSUANCE_ROWS).copy()
    cal["Tender"] = cal["Tender"].dt.strftime("%d-%m-%Y")
    cal["Volume"] = (cal["Volume"] / 1e9).round(1).astype(str) + " bn"
    cols = [
        c
        for c in ["Tender", "Type", "ISIN", "Maturity", "Coupon", "Volume"]
        if c in cal.columns
    ]
    return [
        st.heading("German Federal Securities: Upcoming Auctions"),
        st.build_table(cal[cols], st.table_style_econ_releases),
        st.source_note("Deutsche Finanzagentur."),
    ]


def section_euribor(win: Window) -> List:
    """Current Euribor fixings.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    return [
        st.heading("Euribor Rates"),
        st.build_table(MACRO.get_euribor_rates(), st.table_style_eurex_events),
    ]


def section_ram_prices(win: Window) -> List:
    """US retail DDR5 kit prices and DRAM spot chip prices in USD.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        List: List of output flowables or records described above.
    """
    prices = RAM.get_ram_prices()
    summary = RAM.get_ram_price_summary(prices)
    shown = summary.copy()
    shown["As of"] = pd.to_datetime(shown["As of"]).dt.strftime("%d %b %Y")
    shown = _fmt_cols(
        shown,
        {
            "Latest (USD)": "{:,.2f}",
            "7-day %": "{:+.1f}%",
            "30-day %": "{:+.1f}%",
        },
    )
    by_series = summary.set_index("Series")
    bullets = []
    kit_label = cfg.RAM_PRICE_SERIES.get("RTL-32G")
    if kit_label in by_series.index and pd.notna(by_series.loc[kit_label, "30-day %"]):
        kit = by_series.loc[kit_label]
        bullets.append(
            f"A retail 32GB DDR5 kit (2x16GB) costs USD {kit['Latest (USD)']:,.0f} "
            f"({kit['30-day %']:+.1f}% in 30 days)."
        )
    spot_label = cfg.RAM_PRICE_SERIES.get("DDR5-16G")
    if spot_label in by_series.index and pd.notna(by_series.loc[spot_label, "30-day %"]):
        spot = by_series.loc[spot_label]
        bullets.append(
            f"DDR5 16Gb spot chips trade at USD {spot['Latest (USD)']:,.2f} per chip "
            f"({spot['30-day %']:+.1f}% in 30 days)."
        )
    out: List = [
        st.heading(
            "Computer RAM Prices",
            f"US retail DDR5 kits and DRAM spot chips · USD · daily since {prices.index.min():%d %b %Y}",
        ),
        st.build_table(
            shown, st.table_style_eurex_events, col_widths=_equal_widths(shown, 190)
        ),
        *_chart_or_note(
            st.line_chart(
                RAM.get_ram_price_index(prices),
                "Date",
                "Index",
                "Series",
                title_y="Index (start = 100)",
            ),
            "RamPrices.png",
        ),
    ]
    if bullets:
        out += st.bullets(bullets)
    out += [
        st.note(
            "Retail series are US DDR5 kit prices (cheapest qualified listings); "
            "spot series are DRAM chip session-average prices, USD per chip. "
            "The free feed's daily history currently starts in September 2026, "
            "so changes are index-style indications, not transaction prices."
        ),
        st.source_note(
            "Data via GeniusTechLab RAM Price Tracker (https://geniustechlab.com/tools/ram-price-tracker), "
            "upstream MemoryIndex; licensed CC BY 4.0."
        ),
    ]
    return out


# name -> (title shown in contents, builder)
SECTION_BUILDERS: Dict[str, Tuple[str, Callable[[Window], List]]] = {
    "energy_dashboard": ("Energy Dashboard", section_energy_dashboard),
    "energy_bias": ("Directional Bias (Energy)", section_energy_bias),
    "source_status": ("Source Status & Freshness", section_source_status),
    "exchange_hours": ("Market Hours", section_exchange_hours),
    "forecast_timeline": ("Forecast Update Timeline", section_forecast_timeline),
    "event_risk": ("Event Risk (This Week)", section_event_risk),
    "energy_prices": ("Energy Prices & Performance", section_energy_prices),
    "energy_spreads": ("Energy Spreads", section_energy_spreads),
    "power_dayahead": ("Power: German Day-Ahead", section_power_dayahead),
    "power_generation": ("Power: German Generation Mix", section_power_generation),
    "power_transition_capture": (
        "Power: Transition & Capture",
        section_power_transition_capture,
    ),
    "fuel_prices": ("German Fuel Prices", section_fuel_prices),
    "ram_prices": ("Computer RAM Prices", section_ram_prices),
    "energy_risk": ("Risk Monitor & Correlations", section_energy_risk),
    "ecb_stress": ("ECB Systemic Stress (CISS)", section_ecb_stress),
    "curve_structure": ("Forward Curves & Term Structure", section_curve_structure),
    "us_fundamentals": ("US Fundamentals (EIA)", section_us_fundamentals),
    "positioning": ("Positioning (CFTC)", section_positioning),
    "power_fundamentals": ("Power: Price Drivers", section_power_fundamentals),
    "spark_spread": ("Clean Spark Spread", section_spark_spread),
    "energy_news": ("Energy Headlines", section_energy_news),
    "economic_calendar": ("Economic Calendar", section_economic_calendar),
    "performance": ("Performance: Major Asset Classes", section_performance),
    "factor_olympics": ("Factor Olympics", section_factor_olympics),
    "yield_curve": ("Yield Curve: Euro Area", section_yield_curve),
    "bund_futures": ("Fixed Income Futures", section_bund_futures),
    "eurex_events": ("Eurex Events", section_eurex_events),
    "central_banks": ("Central Bank Rates", section_central_banks),
    "gas_storage": ("EU Gas Storage", section_gas_storage),
    "lng": ("LNG Send-Out", section_lng),
    "power_outlook": ("Power: Weather Outlook", section_power_outlook),
    "entsoe_zones": ("Power: Cross-Border Prices", section_entsoe_zones),
    "entsoe_forecasts": ("Power: TSO Forecasts", section_entsoe_forecasts),
    "entsoe_accuracy": ("Power: Forecast Accuracy", section_entsoe_accuracy),
    "entsoe_flows": ("Power: Cross-Border Flows", section_entsoe_flows),
    "entsoe_imbalance": ("Power: Imbalance vs Day-Ahead", section_entsoe_imbalance),
    "rebase_grid": ("Power: Grid Balance & Data Freshness", section_rebase_grid),
    "entsoe_outages": ("Power: Generation Outages", section_entsoe_outages),
    "eq_forecasts": ("Power: Energy Quantified", section_eq_forecasts),
    "eq_accuracy": ("Power: Model Accuracy", section_eq_accuracy),
    "forecast_surprise": (
        "Power: Forecast Surprise & Price Impact",
        section_forecast_surprise,
    ),
    "eq_futures": ("Power, Gas & Carbon Futures", section_eq_futures),
    "epex_spot": ("EPEX Spot", section_epex_spot),
    "eex_settlements": ("EEX Settlements", section_eex_settlements),
    "power_benchmarks": ("Power Trading Benchmarks", section_power_benchmarks),
    "credit": ("Sovereign Credit", section_credit),
    "eurex_stats": ("Eurex Statistics", section_eurex_stats),
    "bond_issuance": ("German Bond Auctions", section_bond_issuance),
    "euribor": ("Euribor Rates", section_euribor),
    "news": ("Market News", section_news),
}


# ----------------------------------------------------------------------------
# Report + e-mail
# ----------------------------------------------------------------------------
class ReportFiles(NamedTuple):
    """Everything one run produces: files on disk plus the cid-variant needed to e-mail the HTML."""

    pdf: Path  # printable report
    html: Path  # self-contained HTML (images embedded as data URIs)
    eml: Path  # ready-to-open e-mail draft (HTML body with inline images, PDF attached)
    html_cid: str  # HTML body referencing inline images as cid:...
    images: Dict[str, bytes]  # cid -> PNG bytes


def build_report(win: Window) -> ReportFiles:
    """Run all enabled sections and write PDF, HTML body and .eml draft to the archive folder.

    Args:
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        ReportFiles: ReportFiles: Result described above.
    """
    built: List[Tuple[str, List]] = []
    for name in cfg.ENABLED_SECTIONS:
        title, builder = SECTION_BUILDERS[name]
        logger.info("Building section: %s", name)
        try:
            built.append((title, builder(win)))
        except MissingApiKey as exc:
            logger.info("Section '%s' skipped (no API key yet): %s", name, exc)
        except Exception as exc:  # noqa: BLE001 - skip broken section, keep the newsletter
            logger.error("Section '%s' skipped: %s: %s", name, type(exc).__name__, exc)
    period = win["date_label"]
    cw_label = f"{win['date_label']}  (CW {win['calendar_week']} / {win['year']})"
    stem = f"Newsletter_{win['today']:%Y-%m-%d}"

    # PDF
    story: List = st.cover_page(
        win["calendar_week"],
        win["year"],
        period,
        win["date_label"],
        contents=[t for t, _ in built],
    )
    story.append(PageBreak())
    for _, flowables in built:
        story += [CondPageBreak(3.3 * inch), *flowables, Spacer(1, 8)]
    pdf_path = cfg.ARCHIVE_DIR / f"{stem}.pdf"
    first, later = st.make_page_decorators(cw_label)
    SimpleDocTemplate(
        str(pdf_path),
        pagesize=st.A4,
        title=cfg.REPORT_TITLE,
        author=cfg.REPORT_AUTHOR,
        leftMargin=st.MARGIN,
        rightMargin=st.MARGIN,
        topMargin=0.85 * inch,
        bottomMargin=0.8 * inch,
    ).build(story, onFirstPage=first, onLaterPages=later)
    if not pdf_path.is_file() or pdf_path.stat().st_size < 1024:
        raise RuntimeError(
            f"Generated PDF is missing or unexpectedly small: {pdf_path}"
        )
    with pdf_path.open("rb") as pdf_file:
        if pdf_file.read(5) != b"%PDF-":
            raise RuntimeError(f"Generated file is not a valid PDF: {pdf_path}")
    logger.info("PDF written: %s", pdf_path)

    # HTML e-mail body (same flowables, rendered through their HTML twins)
    preheader = f"{cfg.REPORT_TITLE} {cw_label}: " + ", ".join(t for t, _ in built[:4])
    html = ""
    for max_rows in (
        cfg.HTML_ROW_STEPS
    ):  # shrink long tables until the e-mail HTML stays below Gmail's clipping limit
        html = st.html_report(built, cw_label, win["date_label"], preheader, max_rows)
        if (
            len(
                re.sub(r"@@IMG:[^@]*@@", "cid:chart00000@newsletter", html).encode(
                    "utf-8"
                )
            )
            <= cfg.HTML_MAX_KB * 1024
        ):
            break
        logger.info(
            "HTML body above %d KB with %d rows per table, trimming further",
            cfg.HTML_MAX_KB,
            max_rows,
        )
    html_data, _ = st.embed_images(html, "data")
    html_path = cfg.ARCHIVE_DIR / f"{stem}.html"
    html_path.write_text(html_data, encoding="utf-8")
    html_cid, images = st.embed_images(html, "cid")
    msg = build_email_message(
        html_cid,
        images,
        email_subject(win),
        cfg.EMAIL_SENDER,
        cfg.EMAIL_RECIPIENTS,
        [pdf_path] if cfg.EMAIL_ATTACH_PDF else [],
    )
    eml_path = cfg.ARCHIVE_DIR / f"{stem}.eml"
    eml_path.write_bytes(msg.as_bytes())
    logger.info(
        "HTML written: %s (%.0f KB); draft e-mail: %s",
        html_path,
        html_path.stat().st_size / 1024,
        eml_path,
    )
    return ReportFiles(pdf_path, html_path, eml_path, html_cid, images)


def send_newsletter(files: ReportFiles, win: Window) -> None:
    """Send the HTML newsletter (inline charts) with the PDF attached.

    1. If your own `email_client.send_email` exists it is called (ADAPT the keyword names below to its API).
    2. Otherwise, if config.SMTP_HOST is set, the built-in SMTP sender is used.

    Args:
        files (ReportFiles): Value used to control or describe files for this operation.
        win (Window): Report-window dictionary with the issue date, calendar week, and look-back dates.

    Returns:
        None: None. Performs the documented operation without returning a value.
    """
    subject = email_subject(win)
    attachments = [files.pdf] if cfg.EMAIL_ATTACH_PDF else []
    try:
        # from email_client import send_email  # <- your existing client
        from email_notifier import EmailNotifier

        send_email = True
    except ImportError:
        send_email = None

    sender_email = os.environ.get("SENDER_EMAIL", "").strip()
    sender_password = os.environ.get("SENDER_PASSWORD", "").strip()
    recipient_email = os.environ.get("RECIPIENT_EMAIL", "").strip()
    notifier = EmailNotifier(
        smtp_server="smtp.gmail.com",
        smtp_port=587,
        sender_email=sender_email,
        sender_password=sender_password,
    )
    if send_email is not None:
        # send_email(
        #     to=cfg.EMAIL_RECIPIENTS,
        #     subject=subject,
        #     body=cfg.EMAIL_BODY,
        #     html=files.html_cid,
        #     inline_images=files.images,
        #     attachments=[str(p) for p in attachments],
        # )
        notifier.send_email(
            recipient_email=recipient_email,
            subject=subject,
            body=cfg.EMAIL_BODY,
            html=files.html_cid,
            inline_images=files.images,
            attachments=[str(p) for p in attachments],
        )
        return
    if not cfg.SMTP_HOST:
        raise RuntimeError(
            "No email_client module found and config.SMTP_HOST is empty; open the .eml draft instead."
        )
    msg = build_email_message(
        files.html_cid,
        files.images,
        subject,
        cfg.EMAIL_SENDER,
        cfg.EMAIL_RECIPIENTS,
        attachments,
    )
    with smtplib.SMTP(cfg.SMTP_HOST, cfg.SMTP_PORT) as server:
        server.starttls()
        # if cfg.SMTP_USER:
        if os.environ.get("SENDER_EMAIL", "").strip():
            server.login(
                os.environ["SENDER_EMAIL"],
                os.environ.get("SENDER_PASSWORD", "").strip(),
            )
        server.send_message(msg)
    logger.info("Newsletter sent to %s", ", ".join(cfg.EMAIL_RECIPIENTS))


def main() -> None:
    """CLI entry point: build the report and optionally send it.

    Args:
        None: No caller-supplied arguments.

    Returns:
        None: None. Performs the documented operation without returning a value.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--send", action="store_true", help="send the e-mail after building"
    )
    args = parser.parse_args()
    load_env_file()
    setup_logging()
    create_sub_folders()
    win = get_report_window()
    files = build_report(win)
    if args.send or cfg.SEND_EMAIL:
        send_newsletter(files, win)


if __name__ == "__main__":
    main()
