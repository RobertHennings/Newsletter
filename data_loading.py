"""Standalone data loader classes (prices, macro, power, US fundamentals).

PORTABILITY: this file depends only on pandas, numpy, requests and yfinance. It does NOT import any other
project module. Copy it into another project and use it directly:

    from data_loading import MarketDataLoader, PowerDataLoader
    market = MarketDataLoader()                       # defaults baked into each class
    power = PowerDataLoader(market=market, POWER_COUNTRY="de")   # override any UPPER_CASE setting
    df = power.get_day_ahead_prices()

Inside this project every loader is created with `Loader.from_config(config)`: all UPPER_CASE class
attributes that also exist in config.py are taken from there, so config.py stays the single source of settings.

Conventions
    * One class per data domain, all inherit BaseLoader (HTTP, caching, settings override).
    * Every public method is named get_* and returns a pandas DataFrame / Series (or a tuple of them),
      never styled objects.
    * Settings are class attributes in UPPER_CASE; per-call arguments default to them.
    * Expensive calls are memoised per loader instance (`loader.clear_cache()` resets).
"""

import logging
import os
import time
import xml.etree.ElementTree as ET
import warnings
from functools import wraps
from io import BytesIO, StringIO
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import requests
import yfinance as yf

logger = logging.getLogger("newsletter")

PERFORMANCE_COLUMNS = ["Ticker", "Price", "1-Day %", "7-Day %", "30-Day %", "YtD %"]


# ----------------------------------------------------------------------------
# Generic helpers (kept here so the module stays standalone)
# ----------------------------------------------------------------------------
class MissingApiKey(RuntimeError):
    """Raised when a loader needs an API key that is not configured; the section is skipped, not treated as a bug."""


def load_env_file(path: str = ".env") -> int:
    """Read KEY=VALUE lines from a .env file into os.environ (variables already set win); returns the number loaded."""
    count = 0
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("\"'")
        if key and value and key not in os.environ:
            os.environ[key] = value
            count += 1
    return count


def safe_call(default: Any = None) -> Callable:
    """Decorator: log the exception and return `default` (value or factory) instead of raising."""

    def decorator(func: Callable) -> Callable:
        """Wrap `func` with error handling."""

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            """Call the wrapped function; on error log and return the default."""
            try:
                return func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - one broken source must not kill the report
                logger.warning("%s failed: %s: %s", func.__name__, type(exc).__name__, exc)
                return default() if callable(default) else default

        return wrapper

    return decorator


def cached(func: Callable) -> Callable:
    """Method decorator: memoise per loader instance (identical arguments are downloaded once)."""

    @wraps(func)
    def wrapper(self: "BaseLoader", *args: Any, **kwargs: Any) -> Any:
        """Return the cached result for identical arguments, else compute and store it."""
        key = (func.__name__, repr(args), repr(sorted(kwargs.items())))
        if key not in self._cache:
            self._cache[key] = func(self, *args, **kwargs)
        value = self._cache[key]
        return value.copy() if isinstance(value, (pd.DataFrame, pd.Series)) else value

    return wrapper


def pct_change(current: float, reference: float) -> float:
    """Percentage change from reference to current (NaN-safe)."""
    if reference in (0, None) or pd.isna(reference) or pd.isna(current):
        return float("nan")
    return (current / reference - 1.0) * 100.0


def to_number(series: pd.Series) -> pd.Series:
    """Convert strings like '1,234.5', '2.35%', '+12 bp' to floats (NaN if impossible)."""
    cleaned = series.astype(str).str.replace(r"[,%+]|bp|\s", "", regex=True).str.replace("\u2212", "-", regex=False)
    return pd.to_numeric(cleaned, errors="coerce")


def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns ('a','b') -> 'a b'; drop 'Unnamed' fragments."""
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [" ".join(str(p) for p in col if not str(p).startswith("Unnamed")).strip() for col in df.columns]
    return df


def drop_unnamed(df: pd.DataFrame) -> pd.DataFrame:
    """Drop empty 'Unnamed: n' helper columns that read_html creates."""
    return df.loc[:, [c for c in df.columns if not str(c).startswith("Unnamed")]]


def cap_per_group(df: pd.DataFrame, group_col: str, n: int) -> pd.DataFrame:
    """Keep at most n rows per group, preserving order."""
    return df.groupby(group_col, sort=False, group_keys=False).head(n)


def seasonal_band(series: pd.Series, years: int = 5) -> pd.DataFrame:
    """Compare the current year with the previous `years` years, by ISO week.

    Returns columns: Week, Avg, Min, Max, Current (Avg/Min/Max over the prior years).
    """
    s = series.dropna()
    iso = s.index.isocalendar()
    frame = pd.DataFrame({"v": s.values, "year": iso["year"].values, "week": iso["week"].values}, index=s.index)
    frame = frame[frame["week"] <= 52]
    this_year = frame["year"].max()
    hist = frame[(frame["year"] < this_year) & (frame["year"] >= this_year - years)]
    pivot = hist.pivot_table(index="week", columns="year", values="v", aggfunc="last")
    out = pd.DataFrame({"Avg": pivot.mean(axis=1), "Min": pivot.min(axis=1), "Max": pivot.max(axis=1)})
    out["Current"] = frame[frame["year"] == this_year].groupby("week")["v"].last()
    return out.reset_index(names="Week")


# ----------------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------------
class BaseLoader:
    """Shared plumbing: HTTP helpers, per-instance cache and settings override.

    Settings are UPPER_CASE class attributes. Override them per instance via keyword arguments
    (`MarketDataLoader(VOL_WINDOW=30)`) or all at once from a config module with `from_config`.
    """

    HTTP_HEADERS: Dict[str, str] = {"User-Agent": "Mozilla/5.0 (compatible; FinanceNewsletter/1.0)"}
    HTTP_TIMEOUT: int = 20
    TIMEZONE: str = "Europe/Berlin"
    API_KEY: Optional[str] = None  # explicit key; otherwise the environment variable named by API_KEY_ENV is used
    API_KEY_ENV: str = ""

    def __init__(self, **settings: Any) -> None:
        """Apply setting overrides; unknown names raise so typos are caught early."""
        self._cache: Dict[Any, Any] = {}
        for name, value in settings.items():
            if not name.isupper() or not hasattr(type(self), name):
                raise AttributeError(f"{type(self).__name__} has no setting '{name}'")
            setattr(self, name, value)

    @classmethod
    def from_config(cls, config: Any, **kwargs: Any) -> "BaseLoader":
        """Build a loader taking every matching UPPER_CASE attribute from a config module/object."""
        settings = {n: getattr(config, n) for n in dir(cls) if n.isupper() and hasattr(config, n)}
        return cls(**kwargs, **settings)

    def _api_key(self) -> str:
        """Return the API key (explicit setting, else environment variable); raises MissingApiKey if neither is set."""
        key = self.API_KEY or (os.environ.get(self.API_KEY_ENV, "") if self.API_KEY_ENV else "")
        if not key:
            raise MissingApiKey(
                f"{type(self).__name__}: set the environment variable {self.API_KEY_ENV or 'API_KEY'} (see .env.example)"
            )
        return key

    def clear_cache(self) -> None:
        """Forget all memoised downloads of this loader."""
        self._cache.clear()

    def http_get(self, url: str, **kwargs: Any) -> requests.Response:
        """GET with the configured headers and timeout; raises on HTTP errors unless check=False."""
        kwargs.setdefault("headers", self.HTTP_HEADERS)
        kwargs.setdefault("timeout", self.HTTP_TIMEOUT)
        check = kwargs.pop("check", True)  # check=False: the caller inspects status codes itself
        for attempt in range(2):  # one retry on timeouts / dropped connections
            try:
                resp = requests.get(url, **kwargs)
                break
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 1:
                    raise
                time.sleep(1.5)
        if check:
            resp.raise_for_status()
        return resp

    def read_html_url(self, url: str) -> List[pd.DataFrame]:
        """pandas.read_html via requests (sends a User-Agent); raises if the page has no <table>."""
        html = self.http_get(url).text
        if "<table" not in html:
            raise RuntimeError(f"No <table> in {url} (page is probably rendered with JavaScript)")
        return pd.read_html(StringIO(html))

    def read_csv_url(self, url: str, **kwargs: Any) -> pd.DataFrame:
        """pandas.read_csv via requests."""
        return pd.read_csv(StringIO(self.http_get(url).text), **kwargs)


class MarketDataLoader(BaseLoader):
    """Yahoo Finance based market data: prices, performance, spreads, futures curves, risk and correlation analytics."""

    ANALYTICS_HISTORY_DAYS = 800
    COMMODITY_CURVE_YEARS = 2
    CORRELATION_DAYS = 90
    CORRELATION_TICKERS = {
        "Brent": "BZ=F",
        "WTI": "CL=F",
        "Heating Oil": "HO=F",
        "RBOB": "RB=F",
        "Henry Hub": "NG=F",
        "TTF": "TTF=F",
        "Carbon ETC": "CO2.L",
        "Energy Equities": "XLE",
        "EUR/USD": "EURUSD=X",
    }
    ENERGY_REBASE_DAYS = 90
    EURUSD_TICKER = "EURUSD=X"
    FUT_MONTH_DICT = {
        "January": "F",
        "February": "G",
        "March": "H",
        "April": "J",
        "May": "K",
        "June": "M",
        "July": "N",
        "August": "Q",
        "September": "U",
        "October": "V",
        "November": "X",
        "December": "Z",
    }
    MWH_PER_MMBTU = 0.293071
    SPREAD_HISTORY_DAYS = 180
    VOL_WINDOW = 20

    def _download_close(self, tickers: List[str], start: pd.Timestamp) -> pd.DataFrame:
        """Daily (adjusted) closes, one column per ticker, regardless of yfinance version."""
        data = yf.download(tickers, start=start, auto_adjust=True, progress=False, group_by="column", threads=True)
        close = data["Close"] if "Close" in data else data
        if isinstance(close, pd.Series):
            close = close.to_frame(tickers[0])
        close.index = pd.to_datetime(close.index).tz_localize(None)
        return close

    @cached
    def get_performance_table(self, ticker_dict: Dict[str, str]) -> pd.DataFrame:
        """Price plus 1-day / 7-day / 30-day / year-to-date percentage change per instrument.

        Index = display name, columns = PERFORMANCE_COLUMNS. 7/30-day use calendar days,
        YtD is measured against the last close of the previous year.
        """
        today = pd.Timestamp.now().normalize()
        tickers = list(ticker_dict.values())
        close = self._download_close(tickers, start=pd.Timestamp(year=today.year - 1, month=12, day=1))
        rows = {}
        for name, ticker in ticker_dict.items():
            series = close[ticker].dropna() if ticker in close else pd.Series(dtype=float)
            if len(series) < 2:
                rows[name] = [ticker] + [np.nan] * 5
                continue
            last = series.iloc[-1]

            def ref(days: int) -> float:
                """Last close at least `days` calendar days before the latest close."""
                past = series[series.index <= series.index[-1] - pd.Timedelta(days=days)]
                return past.iloc[-1] if not past.empty else np.nan

            prev_year = series[series.index < pd.Timestamp(year=today.year, month=1, day=1)]
            rows[name] = [
                ticker,
                last,
                pct_change(last, series.iloc[-2]),
                pct_change(last, ref(7)),
                pct_change(last, ref(30)),
                pct_change(last, prev_year.iloc[-1] if not prev_year.empty else series.iloc[0]),
            ]
        result = pd.DataFrame.from_dict(rows, orient="index", columns=PERFORMANCE_COLUMNS)
        return result.copy()

    def get_futures_tickers(self, root: str, years: int, months: Optional[Dict[str, str]] = None) -> List[str]:
        """Yahoo tickers (e.g. CLF27.NYM) for all contracts from next month on, for `years` years."""
        if months is None:
            months = self.FUT_MONTH_DICT
        now = pd.Timestamp.now()
        first = (now + pd.offsets.MonthBegin(1)).normalize()
        codes = list(months.values())
        out = []
        for year in range(now.year, now.year + years):
            for month_no, code in enumerate(codes, start=1):
                if pd.Timestamp(year=year, month=month_no, day=1) >= first:
                    out.append(f"{root}{code}{str(year)[-2:]}.NYM")
        return out

    @cached
    def get_commodity_futures_curve(
        self, root: str, label: str, years: Optional[int] = None, months: Optional[Dict[str, str]] = None
    ) -> pd.DataFrame:
        """Latest and prior-week closes per futures contract with expiry month."""
        if years is None:
            years = self.COMMODITY_CURVE_YEARS
        if months is None:
            months = self.FUT_MONTH_DICT
        tickers = self.get_futures_tickers(root, years, months)
        data = yf.download(tickers, period="1mo", auto_adjust=True, progress=False)
        close = data["Close"] if "Close" in data else data
        if isinstance(close, pd.Series):
            close = close.to_frame(tickers[0])
        code_to_month = {code: i for i, code in enumerate(months.values(), start=1)}
        rows = []
        for ticker in close.columns:
            last = close[ticker].dropna()
            if last.empty:
                continue
            stem = ticker.split(".")[0]
            year, code = (2000 + int(stem[-2:]), stem[-3])
            prior = last.iloc[-6] if len(last) >= 6 else (last.iloc[-2] if len(last) >= 2 else np.nan)
            rows.append(
                {
                    "Expiry": pd.Timestamp(year=year, month=code_to_month[code], day=1),
                    "Close": last.iloc[-1],
                    "Prior close": prior,
                    "Underlying": label,
                }
            )
        return pd.DataFrame(rows).sort_values("Expiry").reset_index(drop=True)

    def get_price_history(self, ticker_dict: Dict[str, str], days: int) -> pd.DataFrame:
        """Daily closes for the last `days` calendar days; columns = display names, forward-filled."""
        start = pd.Timestamp.now().normalize() - pd.Timedelta(days=days)
        close = self._download_close(list(ticker_dict.values()), start=start)
        close = close.rename(columns={t: n for n, t in ticker_dict.items()})
        return close.ffill().dropna(how="all")

    def get_rebased_prices(self, ticker_dict: Dict[str, str], days: Optional[int] = None) -> pd.DataFrame:
        """Long frame (Date, Instrument, Index) with every series rebased to 100 at the window start."""
        if days is None:
            days = self.ENERGY_REBASE_DAYS
        hist = self.get_price_history(ticker_dict, days).dropna(axis=1, how="all")
        rebased = hist / hist.bfill().iloc[0] * 100
        return rebased.reset_index(names="Date").melt("Date", var_name="Instrument", value_name="Index").dropna()

    def get_energy_spreads(self, days: Optional[int] = None) -> pd.DataFrame:
        """Daily spread series: 3-2-1 crack (USD/bbl), Brent-WTI (USD/bbl), TTF-Henry Hub (USD/MMBtu).

        3-2-1 crack = (2 x RBOB + 1 x heating oil) x 42 gal/bbl - 3 x WTI, divided by 3.
        """
        if days is None:
            days = self.SPREAD_HISTORY_DAYS
        tickers = {
            "WTI": "CL=F",
            "Brent": "BZ=F",
            "RBOB": "RB=F",
            "HO": "HO=F",
            "HH": "NG=F",
            "TTF": "TTF=F",
            "EURUSD": self.EURUSD_TICKER,
        }
        h = self.get_price_history(tickers, days)
        out = pd.DataFrame(index=h.index)
        out["3-2-1 Crack Spread (USD/bbl)"] = (2 * h["RBOB"] * 42 + h["HO"] * 42 - 3 * h["WTI"]) / 3
        out["Brent - WTI (USD/bbl)"] = h["Brent"] - h["WTI"]
        out["TTF - Henry Hub (USD/MMBtu)"] = h["TTF"] * h["EURUSD"] * self.MWH_PER_MMBTU - h["HH"]
        return out.dropna(how="all")

    @cached
    def get_market_risk_table(self, ticker_dict: Dict[str, str]) -> pd.DataFrame:
        """Per instrument: price, 20d realised vol (annualised), its 2y percentile, 52w range position, 50d MA gap."""
        close = self._download_close(
            list(ticker_dict.values()),
            start=pd.Timestamp.now().normalize() - pd.Timedelta(days=self.ANALYTICS_HISTORY_DAYS),
        )
        rows = []
        for name, ticker in ticker_dict.items():
            if ticker not in close:
                continue
            s = close[ticker].dropna()
            if len(s) < 120:
                continue
            ret = np.log(s).diff()
            vol = ret.rolling(self.VOL_WINDOW).std() * np.sqrt(252) * 100
            year = s.iloc[-252:]
            rows.append(
                {
                    "Instrument": name,
                    "Price": s.iloc[-1],
                    f"{self.VOL_WINDOW}d Vol %": vol.iloc[-1],
                    "Vol pctl": (vol.dropna() <= vol.iloc[-1]).mean() * 100,
                    "52w pos. %": (s.iloc[-1] - year.min()) / (year.max() - year.min()) * 100,
                    "vs 50d MA %": pct_change(s.iloc[-1], s.iloc[-50:].mean()),
                }
            )
        return pd.DataFrame(rows)

    @cached
    def get_correlation_matrix(self, days: Optional[int] = None) -> pd.DataFrame:
        """Correlation of daily returns of the configured energy instruments."""
        if days is None:
            days = self.CORRELATION_DAYS
        px_hist = self.get_price_history(self.CORRELATION_TICKERS, days + 30).ffill()
        return px_hist.pct_change().dropna().tail(days).corr()

    def get_curve_structure(self, curves: Dict[str, pd.DataFrame]) -> pd.DataFrame:
        """Term-structure summary: front price, spread to M3/M6/M12 and annualised 12M roll, shape label."""
        rows = []
        for label, c in curves.items():
            c = c.dropna(subset=["Close"]).sort_values("Expiry").reset_index(drop=True)
            if len(c) < 8:
                continue
            front = c["Close"].iloc[0]
            row = {"Market": label, "Front": front}
            for m in (3, 6, 12):
                row[f"M{m} vs front %"] = pct_change(c["Close"].iloc[min(m, len(c) - 1)], front)
            row["Shape (M12)"] = (
                "Contango"
                if row["M12 vs front %"] > 0.5
                else "Backwardation" if row["M12 vs front %"] < -0.5 else "Flat"
            )
            if "Prior close" in c:
                prior = pd.to_numeric(c["Prior close"], errors="coerce")
                prev_front = prior.iloc[0]
                row["Front 1W %"] = pct_change(front, prev_front)
                deferred_ix = min(6, len(c) - 1)
                prev_deferred = prior.iloc[deferred_ix]
                prev_spread = pct_change(prev_deferred, prev_front)
                row["M6 spread 1W change (pp)"] = row["M6 vs front %"] - prev_spread
            rows.append(row)
        return pd.DataFrame(rows)


class MacroDataLoader(BaseLoader):
    """Macro / rates / exchange data from public web pages and APIs: economic calendar, ECB curve, Euribor, bond auctions, Eurex."""

    CENTRAL_BANK_AREAS = {
        "Euro area (ECB)": "XM",
        "United States (Fed)": "US",
        "United Kingdom (BoE)": "GB",
        "Japan (BoJ)": "JP",
        "Switzerland (SNB)": "CH",
        "Canada (BoC)": "CA",
        "Sweden (Riksbank)": "SE",
        "Norway (Norges Bank)": "NO",
    }
    CENTRAL_BANK_HISTORY_DAYS = 900
    BIS_URL = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0"
    CREDIT_RATING_COUNTRIES = ["Germany", "France", "Italy", "United States", "United Kingdom", "Japan"]
    CREDIT_RATING_URL = "https://en.wikipedia.org/wiki/List_of_countries_by_credit_rating"
    CREDIT_RATING_AGENCIES = {"Standard": "S&P", "Fitch": "Fitch", "Moody": "Moody's"}
    CURVE_SPREADS = {"2s10s": ("2Y", "10Y"), "5s30s": ("5Y", "30Y"), "3m10y": ("3M", "10Y")}
    CURVE_FLAT_BP = 10.0
    FRED_API_KEY_ENV = "FRED_API_KEY"
    FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    FRED_API_URL = "https://api.stlouisfed.org/fred/series/observations"
    FRED_CREDIT_SERIES = {
        "US investment grade (ICE BofA OAS)": "BAMLC0A0CM",
        "US high yield (ICE BofA OAS)": "BAMLH0A0HYM2",
        "Euro high yield (ICE BofA OAS)": "BAMLHE00EHYIOAS",
        "Emerging markets corporates (OAS)": "BAMLEMCBPIOAS",
    }
    FRED_US_CURVE = {"3M": "DGS3MO", "2Y": "DGS2", "5Y": "DGS5", "10Y": "DGS10", "30Y": "DGS30"}
    COMING_DAYS = 2
    COUNTRIES = ["USA", "Europe", "China", "Russia"]
    COUNTRY_DICT = {
        "USA": "US",
        "Europe": "EU",
        "Italy": "IT",
        "New Zealand": "NZ",
        "Switzerland": "CH",
        "Australia": "AU",
        "France": "FR",
        "Japan": "JP",
        "South Africa": "ZA",
        "Turkey": "TR",
        "Canada": "CA",
        "Germany": "DE",
        "Mexico": "MX",
        "Spain": "ES",
        "Great Britain": "GB",
        "Belgium": "BE",
        "Austria": "AT",
        "Denmark": "DK",
        "Estonia": "EE",
        "Netherlands": "NL",
        "Portugal": "PT",
        "India": "IN",
        "China": "CN",
        "Taiwan": "TW",
        "Singapore": "SG",
        "South Korea": "KR",
        "Brazil": "BR",
        "Russia": "RU",
        "Saudi Arabia": "SA",
    }
    ECB_CURVE_MATURITIES = ["3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "15Y", "20Y", "30Y"]
    ECB_YIELD_CURVE_URL = "https://data-api.ecb.europa.eu/service/data/YC/B.U2.EUR.4F.G_N_A.SV_C_YM"
    ECONOMIC_CALENDAR_URL = "https://economic-calendar.tradingview.com/events"
    EUREX_DELIVERABLE_BONDS_URL = "https://www.eurex.com/resource/blob/2845860/f4985c36fead0455ec7e29334d7279c1/data/deliverable-bonds-and-conversion-factors.csv"
    EUREX_STATS_URL = "https://www.eurex.com/ex-en/data/statistics/market-statistics-online"
    EURIBOR_URL = "https://www.euribor-rates.eu/de/aktuelle-euribor-werte/"
    GER_ISSUANCE_URL = "https://www.deutsche-finanzagentur.de/en/federal-securities/issuances/issuance-calendar"
    IMPORTANCE_MAPPING = {"Top": 1, "Middle": 0, "Less": -1}
    IMPORTANCE_STARS = {1: "***", 0: "**", -1: "*"}
    INCLUDE_IMPORTANCE = ["Top", "Middle"]
    MARKET_WATCH_URL = "https://www.marketwatch.com/investing/"
    MARKET_WATCH_YEARS = 1

    @cached
    def get_central_bank_rates(
        self, areas: Optional[Dict[str, str]] = None, days: Optional[int] = None
    ) -> pd.DataFrame:
        """Policy rates of the major central banks from the BIS data portal (free, no key).

        Columns: Central bank, Rate %, Previous %, Change (bp), Last change, Latest observation.
        """
        if areas is None:
            areas = self.CENTRAL_BANK_AREAS
        if days is None:
            days = self.CENTRAL_BANK_HISTORY_DAYS
        start = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        codes = "+".join(areas.values())
        raw = self.read_csv_url(f"{self.BIS_URL}/D.{codes}?startPeriod={start}&format=csv")
        raw["TIME_PERIOD"] = pd.to_datetime(raw["TIME_PERIOD"])
        rows = []
        for name, code in areas.items():
            s = raw[raw["REF_AREA"] == code].sort_values("TIME_PERIOD").set_index("TIME_PERIOD")["OBS_VALUE"].dropna()
            if s.empty:
                continue
            current = float(s.iloc[-1])
            changed = s[s != current]
            if changed.empty:
                previous, when = float("nan"), pd.NaT
            else:
                previous = float(changed.iloc[-1])
                when = s[s.index > changed.index[-1]].index[0]
            rows.append(
                {
                    "Central bank": name,
                    "Rate %": current,
                    "Previous %": previous,
                    "Change (bp)": (current - previous) * 100,
                    "Last change": when.strftime("%d.%m.%Y") if pd.notna(when) else "n/a",
                    "Latest observation": s.index[-1].strftime("%d.%m.%Y"),
                }
            )
        return pd.DataFrame(rows)

    @cached
    def get_credit_ratings(self, countries: Optional[List[str]] = None, url: Optional[str] = None) -> pd.DataFrame:
        """Sovereign long-term ratings (S&P, Fitch, Moody's) with outlooks, parsed from Wikipedia's rating lists."""
        from bs4 import BeautifulSoup

        if countries is None:
            countries = self.CREDIT_RATING_COUNTRIES
        if url is None:
            url = self.CREDIT_RATING_URL
        soup = BeautifulSoup(self.http_get(url).text, "lxml")
        per_agency: Dict[str, pd.DataFrame] = {}
        for table in soup.find_all("table", class_="wikitable"):
            heading = table.find_previous(["h2", "h3"])
            title = heading.get_text(" ", strip=True) if heading else ""
            for key, label in self.CREDIT_RATING_AGENCIES.items():
                if key.lower() in title.lower() and label not in per_agency:
                    df = pd.read_html(StringIO(str(table)))[0]
                    if {"Rating", "Outlook"} <= set(df.columns):
                        df = df.rename(columns={df.columns[0]: "Country"})
                        for col in df.columns:
                            df[col] = df[col].astype(str).str.replace(r"\[.*?\]", "", regex=True).str.strip()
                        per_agency[label] = df.set_index("Country")
        if not per_agency:
            raise RuntimeError("no rating tables found on the page (layout changed?)")
        rows = []
        for country in countries:
            row: Dict[str, Any] = {"Country": country}
            for label, df in per_agency.items():
                if country in df.index:
                    r = df.loc[country]
                    row[label] = f"{r['Rating']} ({r['Outlook']})"
                else:
                    row[label] = "n/a"
            rows.append(row)
        return pd.DataFrame(rows)

    def get_fred_series(self, series_id: str, start: Optional[str] = None) -> pd.Series:
        """One FRED series as a float Series indexed by date (no key needed; uses FRED_API_KEY if it is set).

        The CSV endpoint of FRED blocks browser-like User-Agents, so plain python-requests headers are used.
        """
        key = os.environ.get(self.FRED_API_KEY_ENV, "")
        if key:
            params = {"series_id": series_id, "api_key": key, "file_type": "json"}
            if start:
                params["observation_start"] = start
            obs = self.http_get(self.FRED_API_URL, params=params, headers={}).json()["observations"]
            frame = pd.DataFrame(obs)
            s = pd.Series(pd.to_numeric(frame["value"], errors="coerce").values, index=pd.to_datetime(frame["date"]))
        else:
            params = {"id": series_id}
            if start:
                params["cosd"] = start
            frame = pd.read_csv(StringIO(self.http_get(self.FRED_CSV_URL, params=params, headers={}, timeout=60).text))
            s = pd.Series(
                pd.to_numeric(frame.iloc[:, 1], errors="coerce").values, index=pd.to_datetime(frame.iloc[:, 0])
            )
        s.name = series_id
        return s.dropna()

    @cached
    def get_credit_spreads(self, series: Optional[Dict[str, str]] = None) -> pd.DataFrame:
        """Corporate credit spreads (option-adjusted, in bp) with 1W / 1M change and the 1-year percentile."""
        if series is None:
            series = self.FRED_CREDIT_SERIES
        start = (pd.Timestamp.now() - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
        rows = []
        for label, sid in series.items():
            s = self.get_fred_series(sid, start) * 100
            last = s.iloc[-1]

            def ago(days: int) -> float:
                """Value `days` before the latest observation."""
                return float(s[s.index <= s.index[-1] - pd.Timedelta(days=days)].iloc[-1])

            year = s[s.index > s.index[-1] - pd.Timedelta(days=365)]
            rows.append(
                {
                    "Index": label,
                    "OAS (bp)": float(last),
                    "1W (bp)": float(last) - ago(7),
                    "1M (bp)": float(last) - ago(30),
                    "1Y percentile": float((year < last).mean() * 100),
                    "As of": s.index[-1].strftime("%d.%m.%Y"),
                }
            )
        return pd.DataFrame(rows)

    def _curve_label(self, basis_points: float) -> str:
        """Name the curve shape from a spread in bp (Normal / Flat / Inverted)."""
        if basis_points < -self.CURVE_FLAT_BP:
            return "Inverted"
        return "Flat" if basis_points <= self.CURVE_FLAT_BP else "Normal"

    @cached
    def get_curve_formations(self) -> pd.DataFrame:
        """Curve spreads (2s10s, 5s30s, 3m10y) in bp for the Euro AAA curve (ECB) and US Treasuries (FRED)."""
        curves: Dict[str, Dict[str, float]] = {"Euro area (AAA)": self.get_ecb_yield_curve()[0]["Last"].to_dict()}
        start = (pd.Timestamp.now() - pd.Timedelta(days=15)).strftime("%Y-%m-%d")
        curves["United States"] = {
            m: float(self.get_fred_series(sid, start).iloc[-1]) for m, sid in self.FRED_US_CURVE.items()
        }
        rows = []
        for country, yields in curves.items():
            for name, (short, long) in self.CURVE_SPREADS.items():
                if short in yields and long in yields:
                    bp = (yields[long] - yields[short]) * 100
                    rows.append(
                        {
                            "Country": country,
                            "Spread": name,
                            "Basis Points": round(bp, 1),
                            "Curve Formation": self._curve_label(bp),
                        }
                    )
        return pd.DataFrame(rows)

    def get_economic_calendar(
        self,
        start_date: pd.Timestamp,
        countries: Optional[List[str]] = None,
        coming_days: Optional[int] = None,
        include_importance: Optional[List[str]] = None,
        url: Optional[str] = None,
    ) -> pd.DataFrame:
        """Upcoming macro releases from the TradingView calendar, filtered by importance."""
        if countries is None:
            countries = self.COUNTRIES
        if coming_days is None:
            coming_days = self.COMING_DAYS
        if include_importance is None:
            include_importance = self.INCLUDE_IMPORTANCE
        if url is None:
            url = self.ECONOMIC_CALENDAR_URL
        start = start_date.tz_localize(self.TIMEZONE) if start_date.tzinfo is None else start_date
        fmt = "%Y-%m-%dT%H:%M:%S.000Z"
        payload = {
            "from": start.tz_convert("UTC").strftime(fmt),
            "to": (start + pd.Timedelta(days=coming_days)).tz_convert("UTC").strftime(fmt),
            "countries": ",".join((self.COUNTRY_DICT[c] for c in countries)),
        }
        headers = {**self.HTTP_HEADERS, "Origin": "https://www.tradingview.com"}
        result = self.http_get(url, params=payload, headers=headers).json()["result"]
        cal = pd.DataFrame(result)
        if cal.empty:
            return cal
        wanted = [self.IMPORTANCE_MAPPING[i] for i in include_importance]
        cal = cal[cal["importance"].isin(wanted)].copy()
        cal["date"] = pd.to_datetime(cal["date"], utc=True).dt.tz_convert(self.TIMEZONE)
        cal = cal.sort_values(["date", "importance"], ascending=[True, False])
        cal["Time"] = cal["date"].dt.strftime("%H:%M")
        cal["date"] = cal["date"].dt.strftime("%d-%m-%y")
        cal["importance"] = cal["importance"].map(self.IMPORTANCE_STARS)
        cal = cal.rename(columns={"importance": "imp"}).fillna("")
        cal.columns = [c.capitalize() for c in cal.columns]
        return cal.reset_index(drop=True)

    def get_euribor_rates(self, url: Optional[str] = None) -> pd.DataFrame:
        """Current Euribor fixings."""
        if url is None:
            url = self.EURIBOR_URL
        return self.read_html_url(url)[0].rename(columns={"Unnamed: 0": ""})

    def get_german_bond_issuance(self, url: Optional[str] = None) -> pd.DataFrame:
        """Upcoming German federal securities auctions (Deutsche Finanzagentur).

        Columns: Tender (datetime), Type, ISIN, Volume (EUR), Coupon (%), Maturity.
        """
        if url is None:
            url = self.GER_ISSUANCE_URL
        cal = pd.concat([t for t in self.read_html_url(url) if "Issuance" in t.columns], ignore_index=True)
        cal["Tender"] = pd.to_datetime(cal["Date"], format="%d.%m.%Y", errors="coerce")
        cal = cal.dropna(subset=["Tender"]).sort_values("Tender").reset_index(drop=True)
        cal["Type"] = cal["Issuance"].str.split().str[0]
        cal["ISIN"] = cal["Issuance"].str.split().str[-1]
        cal["Volume"] = to_number(cal["Volume"].str.extract("([\\d.,]+)")[0]) * 1000000000.0
        cal["Coupon"] = to_number(cal["Coupon"].str.extract("([\\d.,]+)")[0]).fillna(0.0)
        return cal[["Tender", "Type", "ISIN", "Volume", "Coupon", "Maturity"]]

    def get_ecb_yield_curve(
        self, maturities: Optional[Sequence[str]] = None, url: Optional[str] = None
    ) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Euro-area AAA government spot curve from the ECB (free, no key).

        Returns (wide table: maturity x [Last, 1M Ago, 6M Ago], long plotting frame).
        """
        if maturities is None:
            maturities = self.ECB_CURVE_MATURITIES
        if url is None:
            url = self.ECB_YIELD_CURVE_URL
        start = (pd.Timestamp.now() - pd.Timedelta(days=220)).strftime("%Y-%m-%d")
        series = "+".join((f"SR_{m}" for m in maturities))
        raw = self.read_csv_url(f"{url}.{series}?startPeriod={start}&format=csvdata")
        px = raw.pivot(index="TIME_PERIOD", columns="DATA_TYPE_FM", values="OBS_VALUE")
        px.index = pd.to_datetime(px.index)
        px = px.sort_index()
        last_day = px.index[-1]

        def at(days: int) -> pd.Series:
            """Curve observed `days` before the latest date."""
            return px[px.index <= last_day - pd.Timedelta(days=days)].iloc[-1]

        wide = pd.DataFrame({"6M Ago": at(182), "1M Ago": at(30), "Last": px.iloc[-1]})
        wide = wide.loc[[f"SR_{m}" for m in maturities]].round(3)
        wide.index = [m for m in maturities]
        wide.index.name = "Gov. Bond Maturity"
        long = wide.reset_index().melt(id_vars="Gov. Bond Maturity", var_name="T Comp", value_name="Gov. Bond Yield")
        return (wide, long)

    def get_market_watch_data(
        self,
        symbol: str,
        instrument_type: str,
        end_date: pd.Timestamp,
        years: Optional[int] = None,
        base_url: Optional[str] = None,
    ) -> pd.DataFrame:
        """Daily price history of a MarketWatch 'future' or 'bond' symbol, newest first.

        MarketWatch only serves ~1 year per request, so the span is fetched in 365-day chunks.
        """
        if years is None:
            years = self.MARKET_WATCH_YEARS
        if base_url is None:
            base_url = self.MARKET_WATCH_URL
        country = "countrycode=de&iso=xeur" if instrument_type == "future" else "countrycode=bx"
        chunks = []
        end = pd.Timestamp(end_date).normalize()
        for _ in range(years):
            start = end - pd.Timedelta(days=365)
            url = f"{base_url}{instrument_type}/{symbol}/downloaddatapartial?startdate={start:%m/%d/%Y}%2000:00:00&enddate={end:%m/%d/%Y}%2023:59:59&daterange=d30&frequency=p1d&csvdownload=true&downloadpartial=false&newdates=false&{country}"
            chunks.append(self.read_csv_url(url, index_col=0))
            end = start - pd.Timedelta(days=1)
        return pd.concat(chunks)

    def get_eurex_deliverable_bonds(self, url: Optional[str] = None) -> pd.DataFrame:
        """Raw Eurex deliverable bonds + conversion factors (filter with util.filter_deliverable_bonds)."""
        if url is None:
            url = self.EUREX_DELIVERABLE_BONDS_URL
        return self.read_csv_url(url, sep=";")

    def get_eurex_daily_stats(self, url: Optional[str] = None) -> pd.DataFrame:
        """Eurex traded contracts / open interest by product group; 'Total' is numeric."""
        if url is None:
            url = self.EUREX_STATS_URL
        stats = self.read_html_url(url)[0]
        stats = stats.drop(columns=[c for c in stats.columns if str(c) == "Unnamed: 0"])
        stats = stats.rename(columns={"Unnamed: 2": "Category"})
        stats["Total"] = to_number(stats["Total"])
        return stats


class PowerDataLoader(BaseLoader):
    """European power market data from the Energy-Charts API (Fraunhofer ISE): day-ahead prices, generation, price drivers, spark spread."""

    CARBON_PRICE_TICKER = "CO2.L"
    ENERGY_CHARTS_URL = "https://api.energy-charts.info"
    GAS_CO2_T_PER_MWH_TH = 0.202
    GAS_PLANT_EFFICIENCY = 0.55
    POWER_BIDDING_ZONE = "DE-LU"
    POWER_COUNTRY = "de"
    POWER_FUNDAMENTALS_DAYS = 60
    POWER_GENERATION_DAYS = 14
    POWER_GENERATION_GROUPS = {
        "Wind": ["Wind onshore", "Wind offshore"],
        "Solar": ["Solar"],
        "Hydro": ["Hydro Run-of-River", "Hydro water reservoir"],
        "Biomass": ["Biomass"],
        "Lignite": ["Fossil brown coal / lignite"],
        "Hard coal": ["Fossil hard coal"],
        "Gas": ["Fossil gas", "Fossil coal-derived gas"],
        "Other": ["Fossil oil", "Geothermal", "Waste", "Other"],
    }
    POWER_OUTLOOK_DAYS = 4
    POWER_STATS_WINDOWS = [7, 30, 90]
    SPARK_HISTORY_DAYS = 120

    def __init__(self, market: Optional["MarketDataLoader"] = None, **settings: Any) -> None:
        """Create the loader. `market` supplies prices for the spark spread (a default one is created if omitted)."""
        super().__init__(**settings)
        self.market = (
            market
            if market is not None
            else MarketDataLoader(
                HTTP_HEADERS=self.HTTP_HEADERS, HTTP_TIMEOUT=self.HTTP_TIMEOUT, TIMEZONE=self.TIMEZONE
            )
        )

    def _energy_charts(self, endpoint: str, **params: str) -> dict:
        """GET a JSON endpoint of the Energy-Charts API (throttled, retries on HTTP 429)."""
        for attempt in range(4):
            time.sleep(0.4)
            try:
                return self.http_get(f"{self.ENERGY_CHARTS_URL}/{endpoint}", params=params).json()
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code != 429 or attempt == 3:
                    raise
                time.sleep(3 * (attempt + 1))
        raise RuntimeError("unreachable")

    def get_day_ahead_prices(self, days_back: int = 2, days_ahead: int = 1) -> pd.DataFrame:
        """Hourly day-ahead power prices (EUR/MWh) for the German bidding zone.

        Columns: Time (Berlin, tz-naive), Price. Includes the next day once it is published.
        """
        today = pd.Timestamp.now().normalize()
        data = self._energy_charts(
            "price",
            bzn=self.POWER_BIDDING_ZONE,
            start=(today - pd.Timedelta(days=days_back)).strftime("%Y-%m-%d"),
            end=(today + pd.Timedelta(days=days_ahead)).strftime("%Y-%m-%d"),
        )
        s = pd.Series(data["price"], index=pd.to_datetime(data["unix_seconds"], unit="s", utc=True))
        s.index = s.index.tz_convert(self.TIMEZONE).tz_localize(None)
        hourly = s.dropna().resample("h").mean()
        return hourly.rename("Price").rename_axis("Time").reset_index()

    def get_power_generation(self, days: Optional[int] = None) -> pd.DataFrame:
        """Daily average German net generation (GW) per technology group; long format.

        Columns: Date, Technology, GW. Groups are defined in config.POWER_GENERATION_GROUPS.
        """
        if days is None:
            days = self.POWER_GENERATION_DAYS
        today = pd.Timestamp.now().normalize()
        data = self._energy_charts(
            "public_power",
            country=self.POWER_COUNTRY,
            start=(today - pd.Timedelta(days=days)).strftime("%Y-%m-%d"),
            end=today.strftime("%Y-%m-%d"),
        )
        idx = pd.to_datetime(data["unix_seconds"], unit="s", utc=True).tz_convert(self.TIMEZONE).tz_localize(None)
        raw = {p["name"]: pd.Series(p["data"], index=idx, dtype="float") for p in data["production_types"]}
        grouped = {
            group: sum((raw[n] for n in names if n in raw), start=pd.Series(0.0, index=idx)).clip(lower=0)
            for group, names in self.POWER_GENERATION_GROUPS.items()
        }
        daily = pd.DataFrame(grouped).dropna(how="all").resample("D").mean() / 1000.0
        daily = daily.iloc[:-1] if len(daily) > 1 and daily.index[-1] >= today else daily
        daily.index = daily.index.strftime("%d.%m.")
        return daily.round(1).reset_index(names="Date").melt("Date", var_name="Technology", value_name="GW")

    @cached
    def get_power_fundamentals(self, days: Optional[int] = None) -> pd.DataFrame:
        """Hourly German price joined with load, wind+solar and residual load (GW).

        Columns: Time, Price, Load, Wind+Solar, Residual, RE share %.
        """
        if days is None:
            days = self.POWER_FUNDAMENTALS_DAYS
        today = pd.Timestamp.now().normalize()
        start, end = ((today - pd.Timedelta(days=days)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d"))
        data = self._energy_charts("public_power", country=self.POWER_COUNTRY, start=start, end=end)
        idx = pd.to_datetime(data["unix_seconds"], unit="s", utc=True).tz_convert(self.TIMEZONE).tz_localize(None)
        raw = {p["name"]: pd.Series(p["data"], index=idx, dtype="float") for p in data["production_types"]}
        wind_solar = sum((raw[n].fillna(0) for n in ("Wind onshore", "Wind offshore", "Solar") if n in raw))
        load = raw["Load"]
        power = pd.DataFrame({"Load": load / 1000, "Wind+Solar": wind_solar / 1000}).resample("h").mean()
        power["Residual"] = power["Load"] - power["Wind+Solar"]
        power["RE share %"] = power["Wind+Solar"] / power["Load"] * 100
        price = self.get_day_ahead_prices(days_back=days, days_ahead=0).set_index("Time")["Price"]
        return power.join(price, how="inner").dropna().reset_index(names="Time")

    def get_power_price_stats(self, price: pd.DataFrame) -> pd.DataFrame:
        """Day-ahead statistics over rolling windows: average, p10, p90, max, negative hours, hours > 200."""
        rows = []
        end = price["Time"].max()
        for days in self.POWER_STATS_WINDOWS:
            w = price[price["Time"] > end - pd.Timedelta(days=days)]["Price"]
            rows.append(
                {
                    "Window": f"Last {days}d",
                    "Avg": w.mean(),
                    "P10": w.quantile(0.1),
                    "P90": w.quantile(0.9),
                    "Max": w.max(),
                    "Neg. hours": int((w < 0).sum()),
                    "Hours > 200": int((w > 200).sum()),
                }
            )
        return pd.DataFrame(rows)

    @cached
    def get_clean_spark_spread(self, days: Optional[int] = None) -> pd.DataFrame:
        """Daily German base power vs gas-fired generation cost (EUR/MWh_el).

        Columns: Power, Gas cost, Carbon cost, Clean spark spread. Gas cost = TTF / efficiency,
        carbon cost = carbon price x 0.202 / efficiency. The carbon series is a proxy (see config).
        """
        if days is None:
            days = self.SPARK_HISTORY_DAYS
        eff = self.GAS_PLANT_EFFICIENCY
        price = self.get_day_ahead_prices(days_back=days, days_ahead=0)
        power = price.set_index("Time")["Price"].resample("D").mean()
        mk = self.market.get_price_history({"TTF": "TTF=F", "Carbon": self.CARBON_PRICE_TICKER}, days + 10)
        mk.index = pd.to_datetime(mk.index).normalize()
        df = pd.DataFrame({"Power": power}).join(mk.reindex(power.index, method="ffill")).dropna()
        df["Gas cost"] = df["TTF"] / eff
        df["Carbon cost"] = df["Carbon"] * self.GAS_CO2_T_PER_MWH_TH / eff
        df["Clean spark spread"] = df["Power"] - df["Gas cost"] - df["Carbon cost"]
        return df[["Power", "Gas cost", "Carbon cost", "Clean spark spread"]]

    @cached
    def get_power_outlook(self, days: Optional[int] = None) -> pd.DataFrame:
        """Hourly forecast (GW) for German wind and solar generation, one request per day.

        Columns: Time, Wind onshore, Wind offshore, Solar, Wind. Days without a published forecast are skipped.
        """
        if days is None:
            days = self.POWER_OUTLOOK_DAYS
        today = pd.Timestamp.now().normalize()
        frames = []
        for offset in range(days):
            day = (today + pd.Timedelta(days=offset)).strftime("%Y-%m-%d")
            parts = {}
            for key, kind in {
                "Wind onshore": "wind_onshore",
                "Wind offshore": "wind_offshore",
                "Solar": "solar",
            }.items():
                try:
                    d = self._energy_charts(
                        "public_power_forecast",
                        country=self.POWER_COUNTRY,
                        production_type=kind,
                        forecast_type="current",
                        start=day,
                        end=day,
                    )
                except requests.HTTPError:
                    break
                idx = pd.to_datetime(d["unix_seconds"], unit="s", utc=True).tz_convert(self.TIMEZONE).tz_localize(None)
                parts[key] = pd.Series(d["forecast_values"], index=idx, dtype="float")
            if len(parts) < 3:
                continue
            day_df = pd.DataFrame(parts).resample("h").mean() / 1000
            if day_df.notna().any().any():
                frames.append(day_df.dropna(how="all"))
        if not frames:
            raise RuntimeError("no forecast published")
        df = pd.concat(frames)
        df = df[~df.index.duplicated()]
        df["Wind"] = df["Wind onshore"] + df["Wind offshore"]
        return df.reset_index(names="Time")


class EnergyFundamentalsLoader(BaseLoader):
    """US energy fundamentals: EIA weekly storage / inventories and CFTC managed-money positioning."""

    CFTC_HISTORY_YEARS = 3
    CFTC_MARKETS = {
        "WTI (NYMEX)": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
        "Brent (NYMEX)": "BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE",
        "Henry Hub (NYMEX)": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
        "RBOB Gasoline": "GASOLINE RBOB - NEW YORK MERCANTILE EXCHANGE",
        "NY Harbor ULSD": "NY HARBOR ULSD - NEW YORK MERCANTILE EXCHANGE",
    }
    CFTC_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
    EIA_BAND_YEARS = 5
    EIA_SERIES = {
        "US Crude Stocks ex SPR": ("pet", "WCESTUS1", 1000.0, "mb"),
        "Cushing Crude Stocks": ("pet", "W_EPC0_SAX_YCUOK_MBBL", 1000.0, "mb"),
        "US Motor Gasoline Stocks": ("pet", "WGTSTUS1", 1000.0, "mb"),
        "US Distillate Stocks": ("pet", "WDISTUS1", 1000.0, "mb"),
        "US Natural Gas Storage (L48)": ("ng", "NW2_EPG0_SWO_R48_BCF", 1.0, "Bcf"),
    }
    EIA_URL = "https://www.eia.gov/dnav/{area}/hist_xls/{series}w.xls"

    @cached
    def get_eia_series(self, label: str) -> pd.Series:
        """Weekly EIA series (converted to its display unit), indexed by week-ending date."""
        area, series, divisor, _ = self.EIA_SERIES[label]
        raw = self.http_get(self.EIA_URL.format(area=area, series=series)).content
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = pd.read_excel(BytesIO(raw), sheet_name="Data 1", header=2)
        s = pd.Series(df.iloc[:, 1].values, index=pd.to_datetime(df.iloc[:, 0])).dropna()
        return (s / divisor).rename(label)

    def get_eia_summary(self) -> pd.DataFrame:
        """Latest weekly level, change vs previous week, and deviation from the 5-year average (same week)."""
        rows = []
        for label, (_, _, _, unit) in self.EIA_SERIES.items():
            try:
                s = self.get_eia_series(label)
                band = seasonal_band(s, self.EIA_BAND_YEARS).set_index("Week")
                week = int(s.index[-1].isocalendar()[1])
                avg = band["Avg"].get(week, float("nan"))
                rows.append(
                    {
                        "Series": label,
                        "Week ending": s.index[-1].strftime("%d.%m.%Y"),
                        "Unit": unit,
                        "Level": s.iloc[-1],
                        "w/w": s.iloc[-1] - s.iloc[-2],
                        "5y avg": avg,
                        "vs 5y avg %": pct_change(s.iloc[-1], avg),
                    }
                )
            except Exception as exc:
                logger.warning("EIA series %s failed: %s", label, exc)
        return pd.DataFrame(rows)

    @cached
    def get_cftc_positioning(self, years: Optional[int] = None) -> pd.DataFrame:
        """Managed-money positioning per market, weekly.

        Columns: Date, Market, Long, Short, Net, Open Interest, Net % OI. Markets absent from the
        report are skipped (names are configured in config.CFTC_MARKETS).
        """
        if years is None:
            years = self.CFTC_HISTORY_YEARS
        since = (pd.Timestamp.now() - pd.DateOffset(years=years)).strftime("%Y-%m-%dT00:00:00")
        frames = []
        for label, name in self.CFTC_MARKETS.items():
            params = {
                "$where": f"market_and_exchange_names='{name}' and report_date_as_yyyy_mm_dd>'{since}'",
                "$order": "report_date_as_yyyy_mm_dd",
                "$limit": 5000,
            }
            rows = self.http_get(self.CFTC_URL, params=params).json()
            if not rows:
                logger.warning("CFTC market not found: %s", name)
                continue
            df = pd.DataFrame(rows)
            frames.append(
                pd.DataFrame(
                    {
                        "Date": pd.to_datetime(df["report_date_as_yyyy_mm_dd"]),
                        "Market": label,
                        "Long": pd.to_numeric(df["m_money_positions_long_all"]),
                        "Short": pd.to_numeric(df["m_money_positions_short_all"]),
                        "Open Interest": pd.to_numeric(df["open_interest_all"]),
                    }
                )
            )
        out = pd.concat(frames, ignore_index=True)
        out["Net"] = out["Long"] - out["Short"]
        out["Net % OI"] = out["Net"] / out["Open Interest"] * 100
        return out

    def get_positioning_summary(self, pos: pd.DataFrame) -> pd.DataFrame:
        """Latest managed-money net position, week-on-week change and 3-year percentile per market."""
        rows = []
        for market, g in pos.groupby("Market", sort=False):
            g = g.sort_values("Date")
            rows.append(
                {
                    "Market": market,
                    "As of": g["Date"].iloc[-1].strftime("%d.%m.%Y"),
                    "Net (contracts)": g["Net"].iloc[-1],
                    "w/w": g["Net"].iloc[-1] - g["Net"].iloc[-2],
                    "Net % OI": g["Net % OI"].iloc[-1],
                    "3y percentile": (g["Net"] <= g["Net"].iloc[-1]).mean() * 100,
                }
            )
        return pd.DataFrame(rows)

    def get_eia_seasonal_band(self, label: str, years: Optional[int] = None) -> pd.DataFrame:
        """Current year vs min / max / average of the previous `years` years by ISO week.

        Columns: Week, Avg, Min, Max, Current.
        """
        return seasonal_band(self.get_eia_series(label), years or self.EIA_BAND_YEARS)


# ----------------------------------------------------------------------------
# Weather-driven renewables outlook (free, no key)
# ----------------------------------------------------------------------------
class WeatherDataLoader(BaseLoader):
    """Open-Meteo weather forecasts turned into an indicative German wind / solar / temperature outlook.

    The conversion is deliberately simple (generic turbine power curve, GHI based PV model) and capacity weighted over a
    handful of regions. Treat it as a directional signal, not as a replacement for TSO or vendor forecasts
    (see EnergyQuantifiedLoader for those).
    """

    OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
    WEATHER_FORECAST_DAYS = 7
    WEATHER_PAST_DAYS = 1
    # name: (lat, lon, wind weight, solar weight, temperature weight)
    WEATHER_SITES = {
        "North Sea": (54.3, 6.8, 0.14, 0.00, 0.00),
        "Schleswig-Holstein": (54.2, 9.2, 0.14, 0.04, 0.00),
        "Hamburg / Lower Saxony": (53.0, 9.5, 0.20, 0.12, 0.18),
        "Brandenburg": (52.5, 13.4, 0.14, 0.14, 0.15),
        "North Rhine-Westphalia": (51.4, 7.6, 0.14, 0.16, 0.30),
        "Hesse / Thuringia": (50.6, 9.6, 0.12, 0.10, 0.17),
        "Baden-Wuerttemberg": (48.6, 9.0, 0.06, 0.20, 0.10),
        "Bavaria": (48.6, 11.6, 0.06, 0.24, 0.10),
    }
    WIND_CAPACITY_GW = 76.0
    SOLAR_CAPACITY_GW = 115.0
    WIND_CUT_IN_MS = 3.0
    WIND_RATED_MS = 10.5  # calibrated against Energy-Charts daily actuals (correlation about 0.98)
    WIND_CUT_OUT_MS = 25.0
    SOLAR_PERFORMANCE_RATIO = 0.65
    HEATING_BASE_TEMP_C = 15.5

    def get_renewable_outlook(self) -> pd.DataFrame:
        """Hourly outlook (local time): Wind GW, Solar GW, Temperature C, Wind index %, Solar index %."""
        names = list(self.WEATHER_SITES)
        params = {
            "latitude": ",".join(str(self.WEATHER_SITES[n][0]) for n in names),
            "longitude": ",".join(str(self.WEATHER_SITES[n][1]) for n in names),
            "hourly": "wind_speed_100m,shortwave_radiation,temperature_2m",
            "wind_speed_unit": "ms",
            "timezone": self.TIMEZONE,
            "forecast_days": self.WEATHER_FORECAST_DAYS,
            "past_days": self.WEATHER_PAST_DAYS,
        }
        payload = self.http_get(self.OPEN_METEO_URL, params=params).json()
        if isinstance(payload, dict):
            payload = [payload]
        wind = solar = temp = None
        for name, site in zip(names, payload):
            hourly = site["hourly"]
            idx = pd.to_datetime(hourly["time"])
            v = pd.Series(hourly["wind_speed_100m"], index=idx, dtype="float")
            ghi = pd.Series(hourly["shortwave_radiation"], index=idx, dtype="float")
            t = pd.Series(hourly["temperature_2m"], index=idx, dtype="float")
            span = self.WIND_RATED_MS - self.WIND_CUT_IN_MS
            cf_wind = ((v - self.WIND_CUT_IN_MS) / span).clip(0, 1) ** 3
            cf_wind = cf_wind.where(v < self.WIND_CUT_OUT_MS, 0.0)
            cf_solar = (ghi / 1000 * self.SOLAR_PERFORMANCE_RATIO).clip(0, 1)
            w_wind, w_solar, w_temp = self.WEATHER_SITES[name][2:]
            wind = cf_wind * w_wind if wind is None else wind + cf_wind * w_wind
            solar = cf_solar * w_solar if solar is None else solar + cf_solar * w_solar
            temp = t * w_temp if temp is None else temp + t * w_temp
        norm = lambda col: sum(self.WEATHER_SITES[n][col] for n in names)  # noqa: E731
        out = pd.DataFrame(
            {
                "Wind index %": wind / norm(2) * 100,
                "Solar index %": solar / norm(3) * 100,
                "Temperature C": temp / norm(4),
            }
        )
        out["Wind GW"] = out["Wind index %"] / 100 * self.WIND_CAPACITY_GW
        out["Solar GW"] = out["Solar index %"] / 100 * self.SOLAR_CAPACITY_GW
        out.index.name = "Time"
        return out.reset_index()

    def get_daily_outlook(self, hourly: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        """Daily table from the hourly outlook: Wind GWh, Wind avg GW, Solar GWh, Temperature C, Heating degree days."""
        if hourly is None:
            hourly = self.get_renewable_outlook()
        h = hourly.set_index("Time")
        today = pd.Timestamp.now().normalize()
        daily = pd.DataFrame(
            {
                "Wind GWh": h["Wind GW"].resample("D").sum(),
                "Wind avg GW": h["Wind GW"].resample("D").mean(),
                "Solar GWh": h["Solar GW"].resample("D").sum(),
                "Temperature C": h["Temperature C"].resample("D").mean(),
            }
        )
        daily["Heating degree days"] = (self.HEATING_BASE_TEMP_C - daily["Temperature C"]).clip(lower=0)
        daily = daily[daily.index >= today]
        daily.insert(0, "Day", daily.index.strftime("%a %d.%m."))
        return daily.reset_index(drop=True)


# ----------------------------------------------------------------------------
# GIE AGSI+ gas storage and ALSI LNG terminals (API key required)
# ----------------------------------------------------------------------------
class GasStorageLoader(BaseLoader):
    """EU / country gas storage (AGSI+) and LNG terminals (ALSI) from Gas Infrastructure Europe.

    One free key serves both platforms: register at https://agsi.gie.eu (account -> API access), set GIE_API_KEY.
    The key goes into the `x-key` header. Limit: 60 calls per minute per key; this loader pages with size=300 and
    waits when the platform answers 429. Field names follow the GIE user manual v013.
    """

    API_KEY_ENV = "GIE_API_KEY"
    AGSI_URL = "https://agsi.gie.eu/api"
    ALSI_URL = "https://alsi.gie.eu/api"
    GAS_STORAGE_REGIONS = {
        "EU": "eu",
        "Germany": "DE",
        "Netherlands": "NL",
        "Italy": "IT",
        "France": "FR",
        "Austria": "AT",
    }
    LNG_REGIONS = {"EU": "eu", "Germany": "DE", "Netherlands": "NL", "France": "FR", "Spain": "ES", "Italy": "IT"}
    GAS_STORAGE_HISTORY_YEARS = 5
    GAS_STORAGE_BAND_YEARS = 5
    LNG_HISTORY_DAYS = 400
    # (label, month, day): projection targets of the storage outlook
    GAS_OUTLOOK_TARGETS = (("1 Feb", 2, 1), ("1 Mar", 3, 1), ("1 Apr", 4, 1))
    GAS_OUTLOOK_ANALOG_YEARS = 3

    def _fetch(self, base_url: str, params: Dict[str, Any]) -> pd.DataFrame:
        """Page through one AGSI / ALSI query (size 300) and return the raw `data` rows; waits on HTTP 429."""
        rows: List[dict] = []
        page, last_page = 1, 1
        while page <= last_page:
            for attempt in range(3):
                resp = self.http_get(
                    base_url,
                    params={**params, "size": 300, "page": page},
                    headers={"x-key": self._api_key()},
                    check=False,
                )
                if resp.status_code == 429 and attempt < 2:
                    logger.info("GIE rate limit reached, waiting 60 s")
                    time.sleep(61)
                    continue
                break
            if resp.status_code in (401, 403):
                raise RuntimeError(f"GIE rejected the API key (HTTP {resp.status_code}); check GIE_API_KEY")
            resp.raise_for_status()
            payload = resp.json()
            if "data" not in payload:
                raise RuntimeError(f"GIE error: {payload.get('message', payload)}")
            rows += payload["data"]
            last_page = int(payload.get("last_page", 1) or 1)
            page += 1
        df = pd.DataFrame(rows)
        if df.empty:
            raise RuntimeError("GIE returned no rows")
        return df

    @staticmethod
    def _gas_day(df: pd.DataFrame) -> pd.DatetimeIndex:
        """Gas-day index of a GIE frame (the field is `gasDayStartedOn` in live payloads, `gasDayStart` in the manual)."""
        col = "gasDayStartedOn" if "gasDayStartedOn" in df else "gasDayStart"
        return pd.DatetimeIndex(pd.to_datetime(df[col]), name="Gas day")

    @staticmethod
    def _num(df: pd.DataFrame, column: str) -> pd.Series:
        """Numeric column, NaN when the platform does not deliver it."""
        if column not in df:
            return pd.Series(np.nan, index=df.index)
        return pd.to_numeric(df[column], errors="coerce")

    @staticmethod
    def _nested(df: pd.DataFrame, column: str, key: str) -> pd.Series:
        """Numeric value of a nested field such as inventory.lng."""
        if column not in df:
            return pd.Series(np.nan, index=df.index)
        return pd.to_numeric(df[column].map(lambda v: v.get(key) if isinstance(v, dict) else np.nan), errors="coerce")

    @cached
    def get_gas_storage(self, region: str = "EU", years: Optional[int] = None) -> pd.DataFrame:
        """Daily storage for one region, indexed by gas day.

        Columns: Fill %, Gas TWh, Injection GWh/d, Withdrawal GWh/d, WGV TWh, Inj cap GWh/d, Wd cap GWh/d.
        """
        if years is None:
            years = self.GAS_STORAGE_HISTORY_YEARS
        code = self.GAS_STORAGE_REGIONS[region]
        params: Dict[str, Any] = {"from": (pd.Timestamp.now() - pd.DateOffset(years=years)).strftime("%Y-%m-%d")}
        params["type" if code == "eu" else "country"] = code
        df = self._fetch(self.AGSI_URL, params)
        out = pd.DataFrame(
            {
                "Fill %": self._num(df, "full"),
                "Gas TWh": self._num(df, "gasInStorage"),
                "Injection GWh/d": self._num(df, "injection"),
                "Withdrawal GWh/d": self._num(df, "withdrawal"),
                "WGV TWh": self._num(df, "workingGasVolume"),
                "Inj cap GWh/d": self._num(df, "injectionCapacity"),
                "Wd cap GWh/d": self._num(df, "withdrawalCapacity"),
            }
        )
        out.index = self._gas_day(df)
        return out.sort_index().dropna(subset=["Fill %"])

    def get_gas_storage_summary(self, regions: Optional[Sequence[str]] = None) -> pd.DataFrame:
        """One row per region: fill level, 1-week change, TWh, difference to the same week's prior-years average, net flow."""
        if regions is None:
            regions = list(self.GAS_STORAGE_REGIONS)
        rows = []
        for region in regions:
            s = self.get_gas_storage(region)
            fill = s["Fill %"]
            week = int(fill.index[-1].isocalendar()[1])
            band = seasonal_band(fill, self.GAS_STORAGE_BAND_YEARS).set_index("Week")
            avg = band["Avg"].get(week, float("nan"))
            week_ago = fill[fill.index <= fill.index[-1] - pd.Timedelta(days=7)]
            net = s["Injection GWh/d"].iloc[-1] - s["Withdrawal GWh/d"].iloc[-1]
            rows.append(
                {
                    "Region": region,
                    "Fill %": float(fill.iloc[-1]),
                    "1W (pp)": float(fill.iloc[-1] - week_ago.iloc[-1]) if len(week_ago) else float("nan"),
                    "Gas TWh": float(s["Gas TWh"].iloc[-1]),
                    "vs 5y (pp)": float(fill.iloc[-1] - avg),
                    "Net GWh/d": float(net),
                    "As of": fill.index[-1].strftime("%d.%m.%Y"),
                }
            )
        return pd.DataFrame(rows)

    def get_gas_storage_band(self, region: str = "EU") -> pd.DataFrame:
        """Seasonal band (prior-years Avg / Min / Max by ISO week vs the current year) of the fill level."""
        return seasonal_band(self.get_gas_storage(region)["Fill %"], self.GAS_STORAGE_BAND_YEARS)

    def get_gas_storage_flows(self, region: str = "EU", days: int = 60) -> pd.DataFrame:
        """Injection / withdrawal and their technical capacities for the last `days` gas days, plus utilisation in %.

        Columns: Injection, Withdrawal, Net, Inj utilisation %, Wd utilisation %, 7d net (GWh/d).
        """
        s = self.get_gas_storage(region).tail(days)
        out = pd.DataFrame(
            {
                "Injection": s["Injection GWh/d"],
                "Withdrawal": s["Withdrawal GWh/d"],
                "Net": s["Injection GWh/d"] - s["Withdrawal GWh/d"],
                "Inj utilisation %": 100 * s["Injection GWh/d"] / s["Inj cap GWh/d"],
                "Wd utilisation %": 100 * s["Withdrawal GWh/d"] / s["Wd cap GWh/d"],
            }
        )
        out["7d net"] = out["Net"].rolling(7, min_periods=3).mean()
        return out

    def get_gas_storage_outlook(self, region: str = "EU") -> pd.DataFrame:
        """Indicative fill level at the targets in GAS_OUTLOOK_TARGETS under two simple assumptions.

        'Flow run-rate': the last 7-day average net flow continues unchanged. 'Prior-year analog': the average fill
        change that happened between today's date and the same target in each of the last GAS_OUTLOOK_ANALOG_YEARS
        years is added to today's fill. Both are mechanical extrapolations, not forecasts.
        """
        s = self.get_gas_storage(region)
        fill = s["Fill %"]
        today = fill.index[-1]
        wgv = float(s["WGV TWh"].iloc[-1]) * 1000
        net7 = float((s["Injection GWh/d"] - s["Withdrawal GWh/d"]).tail(7).mean())
        rows = []
        for label, month, day in self.GAS_OUTLOOK_TARGETS:
            target = pd.Timestamp(year=today.year, month=month, day=day)
            if target <= today:
                target = target.replace(year=today.year + 1)
            days = (target - today).days
            run_rate = float(np.clip(fill.iloc[-1] + 100 * net7 * days / wgv, 0, 100)) if wgv else float("nan")
            deltas = []
            for k in range(1, self.GAS_OUTLOOK_ANALOG_YEARS + 1):
                a, b = today - pd.DateOffset(years=k), target - pd.DateOffset(years=k)
                fa, fb = fill[fill.index <= a], fill[fill.index <= b]
                if len(fa) and len(fb) and fb.index[-1] > a:
                    deltas.append(float(fb.iloc[-1] - fa.iloc[-1]))
            analog = float(np.clip(fill.iloc[-1] + np.mean(deltas), 0, 100)) if deltas else float("nan")
            rows.append({"Target": label, "Days": days, "Flow run-rate %": run_rate, "Prior-year analog %": analog})
        return pd.DataFrame(rows)

    @cached
    def get_lng(self, region: str = "EU", days: Optional[int] = None) -> pd.DataFrame:
        """Daily LNG terminal data (ALSI) indexed by gas day.

        Columns: Send-out GWh/d, Inventory 1000 m3, Inventory GWh, DTMI 1000 m3, DTRS GWh/d, Fill %, Send-out utilisation %.
        """
        code = self.LNG_REGIONS[region]
        days = days or self.LNG_HISTORY_DAYS
        params: Dict[str, Any] = {"from": (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")}
        params["type" if code == "eu" else "country"] = code
        df = self._fetch(self.ALSI_URL, params)
        out = pd.DataFrame(
            {
                "Send-out GWh/d": self._num(df, "sendOut"),
                "Inventory 1000 m3": self._nested(df, "inventory", "lng"),
                "Inventory GWh": self._nested(df, "inventory", "gwh"),
                "DTMI 1000 m3": self._nested(df, "dtmi", "lng"),
                "DTRS GWh/d": self._num(df, "dtrs"),
            }
        )
        out["Fill %"] = 100 * out["Inventory 1000 m3"] / out["DTMI 1000 m3"]
        out["Send-out utilisation %"] = 100 * out["Send-out GWh/d"] / out["DTRS GWh/d"]
        out.index = self._gas_day(df)
        return out.sort_index().dropna(subset=["Send-out GWh/d"])

    def get_lng_summary(self, regions: Optional[Sequence[str]] = None) -> pd.DataFrame:
        """One row per region: latest send-out, 7d / 30d averages, send-out utilisation and tank fill."""
        if regions is None:
            regions = list(self.LNG_REGIONS)
        rows = []
        for region in regions:
            try:
                s = self.get_lng(region)
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - some countries have no terminals
                logger.warning("ALSI %s skipped: %s", region, exc)
                continue
            so = s["Send-out GWh/d"]
            rows.append(
                {
                    "Region": region,
                    "Send-out GWh/d": float(so.iloc[-1]),
                    "7d avg": float(so.tail(7).mean()),
                    "30d avg": float(so.tail(30).mean()),
                    "Utilisation %": float(s["Send-out utilisation %"].iloc[-1]),
                    "Tank fill %": float(s["Fill %"].iloc[-1]),
                    "As of": so.index[-1].strftime("%d.%m.%Y"),
                }
            )
        if not rows:
            raise RuntimeError("ALSI returned no LNG data")
        return pd.DataFrame(rows)


# ----------------------------------------------------------------------------
# ENTSO-E Transparency Platform (API key required)
# ----------------------------------------------------------------------------
class EntsoeLoader(BaseLoader):
    """ENTSO-E Transparency Platform REST API (https://web-api.tp.entsoe.eu/api), one XML endpoint for everything.

    Free security token: register at https://transparency.entsoe.eu, e-mail transparency@entsoe.eu with the subject
    'Restful API access', then create the token under My Account Settings; set ENTSOE_API_KEY.
    Time stamps are requested in UTC (yyyymmddHHMM) and returned in local time (TIMEZONE). Day-ahead prices have
    15-minute resolution since the market change in 2025; all `get_*` frames are resampled to hours unless noted.
    Parameter rules (per the platform's guide): A44 needs in_Domain = out_Domain = bidding zone; A65 uses
    outBiddingZone_Domain; A69 / A75 use in_Domain; A11 needs both domains; A85 uses controlArea_Domain.
    """

    API_KEY_ENV = "ENTSOE_API_KEY"
    ENTSOE_URL = "https://web-api.tp.entsoe.eu/api"
    ENTSOE_ZONES = {
        "DE-LU": "10Y1001A1001A82H",
        "FR": "10YFR-RTE------C",
        "NL": "10YNL----------L",
        "BE": "10YBE----------2",
        "AT": "10YAT-APG------L",
        "PL": "10YPL-AREA-----S",
        "CZ": "10YCZ-CEPS-----N",
        "DK1": "10YDK-1--------W",
        "DK2": "10YDK-2--------M",
        "CH": "10YCH-SWISSGRIDZ",
        "ES": "10YES-REE------0",
        "HU": "10YHU-MAVIR----U",
        "IT-North": "10Y1001A1001A73I",
        "NO2": "10YNO-2--------T",
        "SE4": "10Y1001A1001A47J",
    }
    ENTSOE_CONTROL_AREAS = {"DE-LU": "10Y1001A1001A82H"}  # controlArea_Domain for imbalance prices (A85)
    ENTSOE_PRICE_ZONES = ["DE-LU", "FR", "NL", "BE", "AT", "PL", "DK1", "CZ"]
    ENTSOE_FLOW_NEIGHBORS = ["FR", "NL", "BE", "AT", "PL", "CZ", "DK1", "CH"]
    ENTSOE_HOME_ZONE = "DE-LU"
    ENTSOE_SOLAR_WIND = {"Solar": "B16", "Wind offshore": "B18", "Wind onshore": "B19"}
    ENTSOE_PSR_NAMES = {
        "B01": "Biomass",
        "B02": "Lignite",
        "B03": "Coal-derived gas",
        "B04": "Gas",
        "B05": "Hard coal",
        "B06": "Oil",
        "B09": "Geothermal",
        "B10": "Pumped storage",
        "B11": "Run-of-river",
        "B12": "Reservoir hydro",
        "B14": "Nuclear",
        "B15": "Other renewable",
        "B16": "Solar",
        "B17": "Waste",
        "B18": "Wind offshore",
        "B19": "Wind onshore",
        "B20": "Other",
    }
    ENTSOE_OUTAGE_MIN_MW = 300
    ENTSOE_OUTAGE_DAYS_AHEAD = 14

    @staticmethod
    def _strip_ns(tag: str) -> str:
        """Drop the XML namespace from a tag name."""
        return tag.rsplit("}", 1)[-1]

    def _roots(self, **params: Any) -> List[ET.Element]:
        """GET one ENTSO-E request; returns the XML roots (several when the answer is a zip archive).

        Raises RuntimeError with the platform's own reason on 'Acknowledgement' answers, e.g. 'No matching data found'.
        """
        params["securityToken"] = self._api_key()
        for attempt in range(3):
            resp = requests.get(
                self.ENTSOE_URL,
                params=params,
                headers={"User-Agent": self.HTTP_HEADERS["User-Agent"]},
                timeout=self.HTTP_TIMEOUT * 3,
            )
            if resp.status_code in (429, 503) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            break
        if resp.status_code == 401:
            raise RuntimeError("ENTSO-E rejected the token (HTTP 401): check ENTSOE_API_KEY and 'Restful API access'")
        blobs = [resp.content]
        if resp.content[:2] == b"PK":
            import zipfile

            with zipfile.ZipFile(BytesIO(resp.content)) as zf:
                blobs = [zf.read(n) for n in zf.namelist()]
        roots = [ET.fromstring(b) for b in blobs]
        first = roots[0]
        if self._strip_ns(first.tag) == "Acknowledgement_MarketDocument":
            reason = next((el.text for el in first.iter() if self._strip_ns(el.tag) == "text"), "unknown reason")
            raise RuntimeError(f"ENTSO-E: {reason}")
        resp.raise_for_status()
        return roots

    def _query(self, **params: Any) -> ET.Element:
        """GET one ENTSO-E document and return its XML root."""
        return self._roots(**params)[0]

    def _parse_series(self, root: ET.Element, label_tag: str = "") -> pd.DataFrame:
        """Flatten every TimeSeries / Period / Point of a document into a tidy frame: Time (local), Value, Label.

        Missing positions inside a period (curve type A03) are forward-filled; sub-hourly data are returned as is.
        With `label_tag` (for example 'psrType') the text of that element becomes the Label; series that are
        consumption (they carry outBiddingZone_Domain.mRID, e.g. pumped storage pumping) get the suffix ' (cons)'.
        """
        frames = []
        for series in (el for el in root.iter() if self._strip_ns(el.tag) == "TimeSeries"):
            label = ""
            if label_tag:
                label = next((c.text or "" for c in series.iter() if self._strip_ns(c.tag) == label_tag), "")
                if any(self._strip_ns(c.tag) == "outBiddingZone_Domain.mRID" for c in series):
                    label += " (cons)"
            for period in (el for el in series.iter() if self._strip_ns(el.tag) == "Period"):
                parts = {self._strip_ns(c.tag): c for c in period}
                interval = {self._strip_ns(c.tag): c.text for c in parts["timeInterval"]}
                start = pd.Timestamp(interval["start"]).tz_convert("UTC")
                end = pd.Timestamp(interval["end"]).tz_convert("UTC")
                res = parts["resolution"].text
                step = pd.Timedelta(res.replace("PT", "").lower()) if res.startswith("PT") else pd.Timedelta("1D")
                points = {}
                for point in (c for c in period if self._strip_ns(c.tag) == "Point"):
                    p = {self._strip_ns(c.tag): c.text for c in point}
                    value = p.get("price.amount", p.get("quantity"))
                    points[int(p["position"])] = float(value)
                n = int((end - start) / step)
                idx = pd.date_range(start, periods=n, freq=step)
                values = pd.Series(points).reindex(range(1, n + 1)).ffill()
                frames.append(pd.DataFrame({"Time": idx, "Value": values.values, "Label": label}))
        if not frames:
            raise RuntimeError("ENTSO-E returned no data points")
        out = pd.concat(frames, ignore_index=True)
        out["Time"] = out["Time"].dt.tz_convert(self.TIMEZONE).dt.tz_localize(None)
        return out.drop_duplicates(["Time", "Label"]).sort_values("Time").reset_index(drop=True)

    def _window(self, days_back: int, days_ahead: int) -> Dict[str, str]:
        """periodStart / periodEnd parameters (UTC, yyyymmddHHMM) covering local midnight to local midnight."""
        today = pd.Timestamp.now(tz=self.TIMEZONE).normalize()
        fmt = "%Y%m%d%H%M"
        return {
            "periodStart": (today - pd.Timedelta(days=days_back)).tz_convert("UTC").strftime(fmt),
            "periodEnd": (today + pd.Timedelta(days=days_ahead + 1)).tz_convert("UTC").strftime(fmt),
        }

    def _eic(self, zone: Optional[str]) -> str:
        """EIC code of a zone label (home zone when None)."""
        return self.ENTSOE_ZONES[zone or self.ENTSOE_HOME_ZONE]

    # -- prices ---------------------------------------------------------------------------------------------
    def get_day_ahead_prices(self, zone: Optional[str] = None, days_back: int = 3, days_ahead: int = 1) -> pd.DataFrame:
        """Day-ahead price of one bidding zone: columns Time, Price (EUR/MWh), in the market's native resolution."""
        eic = self._eic(zone)
        root = self._query(
            documentType="A44",
            **{"contract_MarketAgreement.type": "A01"},
            in_Domain=eic,
            out_Domain=eic,
            **self._window(days_back, days_ahead),
        )
        df = self._parse_series(root)
        return df.rename(columns={"Value": "Price"})[["Time", "Price"]].groupby("Time", as_index=False).mean()

    def get_zone_price_comparison(
        self, zones: Optional[Sequence[str]] = None, days_back: int = 3, days_ahead: int = 1
    ) -> pd.DataFrame:
        """Hourly day-ahead prices of several zones side by side (index Time, one column per zone)."""
        if zones is None:
            zones = self.ENTSOE_PRICE_ZONES
        cols = {}
        for zone in zones:
            try:
                p = self.get_day_ahead_prices(zone, days_back, days_ahead).set_index("Time")["Price"]
                cols[zone] = p.resample("h").mean()
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - one zone may be missing
                logger.warning("ENTSO-E zone %s skipped: %s", zone, exc)
        if not cols:
            raise RuntimeError("no zone returned prices")
        return pd.DataFrame(cols)

    def get_imbalance_prices(self, zone: Optional[str] = None, days_back: int = 2) -> pd.DataFrame:
        """Imbalance settlement prices (A85) of a control area: columns Time, Imbalance (EUR/MWh, mean of categories)."""
        label = zone or self.ENTSOE_HOME_ZONE
        root = self._query(
            documentType="A85",
            controlArea_Domain=self.ENTSOE_CONTROL_AREAS.get(label, self._eic(label)),
            **self._window(days_back, 0),
        )
        rows: List[dict] = []
        for series in (el for el in root.iter() if self._strip_ns(el.tag) == "TimeSeries"):
            for period in (el for el in series.iter() if self._strip_ns(el.tag) == "Period"):
                parts = {self._strip_ns(c.tag): c for c in period}
                interval = {self._strip_ns(c.tag): c.text for c in parts["timeInterval"]}
                start = pd.Timestamp(interval["start"]).tz_convert("UTC")
                res = parts["resolution"].text
                step = pd.Timedelta(res.replace("PT", "").lower())
                for point in (c for c in period if self._strip_ns(c.tag) == "Point"):
                    p = {self._strip_ns(c.tag): c.text for c in point}
                    value = p.get("imbalance_Price.amount", p.get("price.amount"))
                    if value is not None:
                        rows.append({"Time": start + (int(p["position"]) - 1) * step, "Imbalance": float(value)})
        if not rows:
            raise RuntimeError("ENTSO-E returned no imbalance prices")
        df = pd.DataFrame(rows).groupby("Time", as_index=False)["Imbalance"].mean()
        df["Time"] = df["Time"].dt.tz_convert(self.TIMEZONE).dt.tz_localize(None)
        return df.sort_values("Time").reset_index(drop=True)

    # -- load, generation, forecasts ------------------------------------------------------------------------
    def get_load_forecast(self, zone: Optional[str] = None, days_back: int = 1, days_ahead: int = 2) -> pd.DataFrame:
        """Day-ahead total load forecast (MW) and, where published, actual load: columns Time, Forecast MW, Actual MW."""
        eic = self._eic(zone)
        window = self._window(days_back, days_ahead)
        fc = self._parse_series(self._query(documentType="A65", processType="A01", outBiddingZone_Domain=eic, **window))
        out = fc.rename(columns={"Value": "Forecast MW"})[["Time", "Forecast MW"]]
        try:
            act = self._parse_series(
                self._query(documentType="A65", processType="A16", outBiddingZone_Domain=eic, **window)
            )
            out = out.merge(act.rename(columns={"Value": "Actual MW"})[["Time", "Actual MW"]], on="Time", how="outer")
        except MissingApiKey:
            raise
        except RuntimeError:
            out["Actual MW"] = np.nan
        return out.sort_values("Time").reset_index(drop=True)

    def get_wind_solar_forecast(
        self, zone: Optional[str] = None, days_back: int = 1, days_ahead: int = 2
    ) -> pd.DataFrame:
        """Day-ahead wind and solar generation forecast (MW): columns Time, Solar, Wind offshore, Wind onshore, Wind."""
        eic = self._eic(zone)
        window = self._window(days_back, days_ahead)
        parts = {}
        for label, psr in self.ENTSOE_SOLAR_WIND.items():
            try:
                df = self._parse_series(
                    self._query(documentType="A69", processType="A01", in_Domain=eic, psrType=psr, **window)
                )
                parts[label] = df.groupby("Time")["Value"].sum()
            except MissingApiKey:
                raise
            except RuntimeError as exc:
                logger.warning("ENTSO-E %s forecast not available: %s", label, exc)
        if not parts:
            raise RuntimeError("no wind / solar forecast available")
        out = pd.DataFrame(parts).resample("h").mean()
        out["Wind"] = out[[c for c in ("Wind offshore", "Wind onshore") if c in out]].sum(axis=1)
        return out.rename_axis("Time").reset_index()

    def get_actual_generation(self, zone: Optional[str] = None, days_back: int = 7) -> pd.DataFrame:
        """Actual generation per production type (A75, MW, hourly means): index Time, one column per type.

        Pumped-storage pumping is not included (it is consumption); a 'Wind' and 'Renewables' column are added.
        """
        eic = self._eic(zone)
        root = self._query(documentType="A75", processType="A16", in_Domain=eic, **self._window(days_back, 0))
        df = self._parse_series(root, label_tag="psrType")
        df = df[~df["Label"].str.endswith("(cons)")]
        df["Type"] = df["Label"].map(self.ENTSOE_PSR_NAMES).fillna(df["Label"])
        wide = df.pivot_table(index="Time", columns="Type", values="Value", aggfunc="sum").resample("h").mean()
        wide["Wind"] = wide[[c for c in ("Wind offshore", "Wind onshore") if c in wide]].sum(axis=1)
        ren = ["Biomass", "Geothermal", "Pumped storage", "Run-of-river", "Reservoir hydro", "Other renewable", "Solar"]
        wide["Renewables"] = wide[[c for c in ren if c in wide]].sum(axis=1) + wide["Wind"]
        return wide

    def get_forecast_error(self, zone: Optional[str] = None, days_back: int = 7) -> pd.DataFrame:
        """Day-ahead forecast vs actual for wind and solar (MW, hourly): columns Wind fc, Wind act, Solar fc, Solar act."""
        fc = self.get_wind_solar_forecast(zone, days_back=days_back, days_ahead=0).set_index("Time")
        act = self.get_actual_generation(zone, days_back=days_back)
        out = pd.DataFrame(
            {
                "Wind fc": fc["Wind"],
                "Wind act": act["Wind"],
                "Solar fc": fc["Solar"],
                "Solar act": act["Solar"] if "Solar" in act else np.nan,
            }
        )
        return out.dropna(how="all").dropna(subset=["Wind act"])

    # -- cross-border flows ---------------------------------------------------------------------------------
    def get_crossborder_flows(
        self, zone: Optional[str] = None, neighbors: Optional[Sequence[str]] = None, days_back: int = 3
    ) -> pd.DataFrame:
        """Physical cross-border flows (A11, MW, hourly): net import (+) / export (-) of `zone` per neighbour."""
        eic = self._eic(zone)
        window = self._window(days_back, 0)
        cols = {}
        for n in neighbors or [z for z in self.ENTSOE_FLOW_NEIGHBORS if z != (zone or self.ENTSOE_HOME_ZONE)]:
            try:
                imp = self._parse_series(
                    self._query(documentType="A11", in_Domain=eic, out_Domain=self.ENTSOE_ZONES[n], **window)
                )
                exp = self._parse_series(
                    self._query(documentType="A11", in_Domain=self.ENTSOE_ZONES[n], out_Domain=eic, **window)
                )
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - some borders are not reported
                logger.warning("ENTSO-E flow %s skipped: %s", n, exc)
                continue
            i = imp.groupby("Time")["Value"].sum().resample("h").mean()
            e = exp.groupby("Time")["Value"].sum().resample("h").mean()
            cols[n] = i.sub(e, fill_value=0)
        if not cols:
            raise RuntimeError("no cross-border flows returned")
        out = pd.DataFrame(cols)
        out["Net"] = out.sum(axis=1)
        return out

    # -- outages ----------------------------------------------------------------------------------------------
    def get_outages(self, zone: Optional[str] = None, min_mw: Optional[float] = None) -> pd.DataFrame:
        """Generation unit unavailability (A80) overlapping the next ENTSOE_OUTAGE_DAYS_AHEAD days.

        Columns: Unit, Type, Nominal MW, Unavailable MW, Start, End, Planned (True for planned maintenance).
        Cancelled documents are dropped; the largest outages come first.
        """
        min_mw = self.ENTSOE_OUTAGE_MIN_MW if min_mw is None else min_mw
        roots = self._roots(
            documentType="A80",
            biddingZone_Domain=self._eic(zone),
            **self._window(0, self.ENTSOE_OUTAGE_DAYS_AHEAD),
        )
        rows: List[dict] = []
        for root in roots:
            status = next((c.text for el in root.iter() if self._strip_ns(el.tag) == "docStatus" for c in el), "")
            if status in ("A09", "A13"):  # cancelled / withdrawn
                continue
            for ts in (el for el in root.iter() if self._strip_ns(el.tag) == "TimeSeries"):
                flat: Dict[str, str] = {}
                for el in ts.iter():  # first occurrence of each tag wins
                    flat.setdefault(self._strip_ns(el.tag), (el.text or "").strip())
                nominal = float(flat.get("nominalP") or "nan")
                avail = float(flat.get("quantity") or 0.0)

                def local(key: str) -> Any:
                    """Local-time timestamp of an ISO element, NaT when missing."""
                    return (
                        pd.Timestamp(flat[key]).tz_convert(self.TIMEZONE).tz_localize(None) if flat.get(key) else pd.NaT
                    )

                rows.append(
                    {
                        "Unit": flat.get("Production_RegisteredResource.name") or flat.get("name", ""),
                        "Type": self.ENTSOE_PSR_NAMES.get(flat.get("psrType", ""), flat.get("psrType", "")),
                        "Nominal MW": nominal,
                        "Unavailable MW": nominal - avail,
                        "Start": local("start"),
                        "End": local("end"),
                        "Planned": flat.get("businessType") == "A53",
                    }
                )
        if not rows:
            raise RuntimeError("no outages returned")
        df = pd.DataFrame(rows).drop_duplicates(["Unit", "Start", "End"])
        df = df[df["Unavailable MW"] >= min_mw]
        return df.sort_values("Unavailable MW", ascending=False).reset_index(drop=True)


# ----------------------------------------------------------------------------
# Energy Quantified (API key required; the free tier covers part of the catalogue)
# ----------------------------------------------------------------------------
class EnergyQuantifiedLoader(BaseLoader):
    """Wrapper around the official `energyquantified` Python library (https://energyquantified.com, set EQ_API_KEY).

    Data model (library docs): TIMESERIES curves (actuals) -> `eq.timeseries.load`; INSTANCE curves (forecasts, one
    instance per model run, tags such as 'ec' / 'gfs') -> `eq.instances.latest / relative`; OHLC curves (exchange
    futures) -> `eq.ohlc.*`. Free users see only the latest 30 days of forecast instances.

    Curve names: settings below hold either a full curve name or a search phrase. `resolve_curve` looks the phrase up
    with `eq.metadata.curves(q=...)`, preferring curves your key may read (only_subscribed=True), so a wrong or
    unavailable name degrades to the best match instead of failing. Use `search_curves("de wind")` to browse.
    """

    API_KEY_ENV = "EQ_API_KEY"
    EQ_ACTUAL_CURVES = {
        "DE wind power": "DE Wind Power Production MWh/h 15min Actual",
        "DE solar power": "DE Solar Photovoltaic Production MWh/h 15min Actual",
        "DE consumption": "DE Consumption MWh/h 15min Actual",
    }
    EQ_FORECAST_CURVES = {
        "DE wind power": "DE Wind Power Production MWh/h 15min Forecast",
        "DE solar power": "DE Solar Photovoltaic Production MWh/h 15min Forecast",
        "DE consumption": "DE Consumption MWh/h 15min Forecast",
    }
    EQ_OHLC_CURVES = {"EEX DE Base": "DE Futures Power Base EUR/MWh EEX OHLC"}
    EQ_FORECAST_TAG = "ec"  # model used for day-ahead accuracy; falls back to the curve's first tag
    EQ_HISTORY_DAYS = 14
    EQ_FORECAST_DAYS = 7
    EQ_FREQUENCY = "PT1H"

    @property
    def client(self) -> Any:
        """The authenticated EnergyQuantified client (created on first use)."""
        if "client" not in self._cache:
            try:
                from energyquantified import EnergyQuantified
            except ImportError as exc:
                raise RuntimeError("pip install energyquantified") from exc
            self._cache["client"] = EnergyQuantified(api_key=self._api_key())
        return self._cache["client"]

    def _frequency(self, name: Optional[str] = None) -> Any:
        """Resolve a frequency name such as 'PT1H' / 'P1D' to the library enum."""
        from energyquantified.time import Frequency

        return getattr(Frequency, name or self.EQ_FREQUENCY)

    def search_curves(self, query: str, limit: int = 20, only_subscribed: Optional[bool] = None) -> pd.DataFrame:
        """Find curves by free text: columns Name, Type, Area, Frequency, Unit, Subscription."""
        curves = self.client.metadata.curves(q=query, page_size=limit, only_subscribed=only_subscribed)
        return pd.DataFrame(
            [
                {
                    "Name": c.name,
                    "Type": getattr(c.curve_type, "name", str(c.curve_type)),
                    "Area": getattr(c.area, "tag", str(c.area)),
                    "Frequency": getattr(c.frequency, "name", str(c.frequency)),
                    "Unit": c.unit,
                    "Subscription": str(getattr(c, "subscription", "")),
                }
                for c in curves
            ]
        )

    def resolve_curve(self, name_or_query: str, curve_type: Optional[str] = None) -> str:
        """Exact curve name for a configured name / search phrase (cached); raises RuntimeError when nothing matches."""
        key = ("curve", name_or_query, curve_type)
        if key in self._cache:
            return self._cache[key]
        found: Optional[str] = None
        for only_subscribed in (True, None):
            hits = self.client.metadata.curves(
                q=name_or_query, curve_type=curve_type, only_subscribed=only_subscribed, page_size=10
            )
            names = [c.name for c in hits]
            if names:
                found = name_or_query if name_or_query in names else names[0]
                break
        if found is None:
            raise RuntimeError(f"no Energy Quantified curve matches '{name_or_query}' (try search_curves)")
        if found != name_or_query:
            logger.info("Energy Quantified: '%s' resolved to '%s'", name_or_query, found)
        self._cache[key] = found
        return found

    @staticmethod
    def _to_frame(ts: Any, label: str) -> pd.DataFrame:
        """Convert an EQ Timeseries into a frame with Time (tz-naive local) and one value column named `label`."""
        df = ts.to_pandas_dataframe(name=label, single_level_header=True)
        df.index = pd.to_datetime(df.index)
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df.index.name = "Time"
        return df[[label]]

    def get_timeseries(
        self,
        curve: str,
        label: Optional[str] = None,
        days_back: Optional[int] = None,
        days_ahead: int = 0,
        frequency: Optional[str] = None,
    ) -> pd.DataFrame:
        """Actuals curve (curve_type TIMESERIES) for the last `days_back` days; columns Time, <label>."""
        if days_back is None:
            days_back = self.EQ_HISTORY_DAYS
        today = pd.Timestamp.now().normalize()
        ts = self.client.timeseries.load(
            self.resolve_curve(curve, "TIMESERIES"),
            begin=(today - pd.Timedelta(days=days_back)).date(),
            end=(today + pd.Timedelta(days=days_ahead + 1)).date(),
            frequency=self._frequency(frequency),
        )
        return self._to_frame(ts, label or curve).reset_index()

    def get_actuals_table(
        self, curves: Optional[Dict[str, str]] = None, days_back: Optional[int] = None
    ) -> pd.DataFrame:
        """Several actuals curves side by side (columns Time + one per label, MWh/h); skips unavailable curves."""
        return self._merge(curves or self.EQ_ACTUAL_CURVES, lambda c, l: self.get_timeseries(c, l, days_back))

    def get_forecast(self, curve: str, label: Optional[str] = None, frequency: Optional[str] = None) -> pd.DataFrame:
        """Latest forecast instance of an INSTANCE curve; columns Time, <label>."""
        ts = self.client.instances.latest(self.resolve_curve(curve, "INSTANCE"), frequency=self._frequency(frequency))
        return self._to_frame(ts, label or curve).reset_index()

    def _merge(self, curves: Dict[str, str], fetch: Callable[[str, str], pd.DataFrame]) -> pd.DataFrame:
        """Fetch several curves, merge on Time and skip the ones the key cannot read."""
        merged: Optional[pd.DataFrame] = None
        for label, curve in curves.items():
            try:
                df = fetch(curve, label)
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - free keys cover only some curves
                logger.warning("Energy Quantified curve '%s' skipped: %s", curve, exc)
                continue
            merged = df if merged is None else merged.merge(df, on="Time", how="outer")
        if merged is None:
            raise RuntimeError("none of the configured Energy Quantified curves is available for this key")
        return merged.sort_values("Time").reset_index(drop=True)

    def get_forecast_table(
        self, curves: Optional[Dict[str, str]] = None, frequency: Optional[str] = None
    ) -> pd.DataFrame:
        """Several forecast curves side by side (columns Time + one per label, MWh/h); skips unavailable curves."""
        return self._merge(curves or self.EQ_FORECAST_CURVES, lambda c, l: self.get_forecast(c, l, frequency))

    def get_day_ahead_forecast(self, curve: str, label: str, days_back: Optional[int] = None) -> pd.DataFrame:
        """What the model said the day before: day-ahead 'relative' forecast issued before 12:00 (columns Time, <label>)."""
        from datetime import time as dtime

        name = self.resolve_curve(curve, "INSTANCE")
        tags = self.client.instances.tags(name)
        tag = self.EQ_FORECAST_TAG if self.EQ_FORECAST_TAG in tags else sorted(tags)[0]
        today = pd.Timestamp.now().normalize()
        ts = self.client.instances.relative(
            name,
            begin=(today - pd.Timedelta(days=days_back or self.EQ_HISTORY_DAYS)).date(),
            end=today.date(),
            tag=tag,
            days_ahead=1,
            before_time_of_day=dtime(12, 0),
            issued="latest",
            frequency=self._frequency(),
        )
        return self._to_frame(ts, label).reset_index()

    def get_forecast_accuracy(self, days_back: Optional[int] = None) -> pd.DataFrame:
        """Day-ahead forecast vs actual for every label present in both EQ_FORECAST_CURVES and EQ_ACTUAL_CURVES.

        Columns: Time, then '<label> fc' and '<label> act' (MWh/h).
        """
        merged: Optional[pd.DataFrame] = None
        for label, fc_curve in self.EQ_FORECAST_CURVES.items():
            act_curve = self.EQ_ACTUAL_CURVES.get(label)
            if not act_curve:
                continue
            try:
                fc = self.get_day_ahead_forecast(fc_curve, f"{label} fc", days_back)
                act = self.get_timeseries(act_curve, f"{label} act", days_back)
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Energy Quantified accuracy for '%s' skipped: %s", label, exc)
                continue
            both = fc.merge(act, on="Time", how="inner")
            merged = both if merged is None else merged.merge(both, on="Time", how="outer")
        if merged is None:
            raise RuntimeError("no forecast / actual pair available for this key")
        return merged.sort_values("Time").reset_index(drop=True)

    def get_front_month(
        self, curve: Optional[str] = None, days: int = 90, period: str = "month", front: int = 1
    ) -> pd.DataFrame:
        """Settlement history of a continuous front contract of an OHLC curve; columns Time, Settlement."""
        curve = self.resolve_curve(curve or next(iter(self.EQ_OHLC_CURVES.values())), "OHLC")
        today = pd.Timestamp.now().normalize()
        ts = self.client.ohlc.load_front_as_timeseries(
            curve,
            begin=(today - pd.Timedelta(days=days)).date(),
            end=today.date(),
            period=period,
            front=front,
            fill="fill-holes",
        )
        return self._to_frame(ts, "Settlement").reset_index()

    def get_forward_curve(self, curve: Optional[str] = None) -> pd.DataFrame:
        """Latest settlement of every listed contract as one forward curve.

        Columns: Contract (label such as 'Dec-26', 'Q1-27', 'Cal-27'), Period (Day / Week / Month / Quarter / Season / Year),
        Start, Settlement, plus Trading day in the frame attribute `attrs['traded']` when known.
        """
        name = self.resolve_curve(curve or next(iter(self.EQ_OHLC_CURVES.values())), "OHLC")
        periods = self.client.ohlc.latest_as_periods(name).data
        rows = []
        for p in periods:
            if p.value is None:
                continue
            start, end = pd.Timestamp(p.begin), pd.Timestamp(p.end)
            span = (end - start).days
            if span <= 1:
                kind, label = "Day", start.strftime("%d.%m.")
            elif span <= 7:
                kind, label = "Week", f"W{start.isocalendar()[1]:02d}-{start:%y}"
            elif span <= 31:
                kind, label = "Month", start.strftime("%b-%y")
            elif span <= 92:
                kind, label = "Quarter", f"Q{(start.month - 1) // 3 + 1}-{start:%y}"
            elif span <= 185:
                kind, label = "Season", f"{'Sum' if start.month in (4, 5) else 'Win'}-{start:%y}"
            else:
                kind, label = "Year", f"Cal-{start:%y}"
            rows.append(
                {"Contract": label, "Period": kind, "Start": start.tz_localize(None), "Settlement": float(p.value)}
            )
        if not rows:
            raise RuntimeError(f"no contracts returned for {name}")
        return pd.DataFrame(rows).sort_values("Start").reset_index(drop=True)
