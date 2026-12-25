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
    """Load non-empty key/value assignments from a local environment file.

        Blank lines and comments are ignored. Values may be wrapped in single or double
        quotes; existing process environment variables take precedence over file values.

        Args:
            path (str, optional): File to read. Defaults to ".env".

        Returns:
            int: Number of new environment variables added. Returns zero if the file
            cannot be read.
    """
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
    """Decorator: log the exception and return `default` (value or factory) instead of raising.

        Args:
            default (Any, optional): Value used to control or describe default for this operation. Defaults to None.

        Returns:
            Callable: Callable: Result described above.
    """

    def decorator(func: Callable) -> Callable:
        """Wrap `func` with error handling.

            Args:
                func (Callable): Value used to control or describe func for this operation.

            Returns:
                Callable: Callable: Result described above.
        """

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            """Call the wrapped function; on error log and return the default.

                Args:
                    None: No caller-supplied arguments.

                Returns:
                    Any: Any: Result described above.
            """
            try:
                return func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - one broken source must not kill the report
                logger.warning("%s failed: %s: %s", func.__name__, type(exc).__name__, exc)
                return default() if callable(default) else default

        return wrapper

    return decorator


def cached(func: Callable) -> Callable:
    """Method decorator: memoise per loader instance (identical arguments are downloaded once).

        Args:
            func (Callable): Value used to control or describe func for this operation.

        Returns:
            Callable: Callable: Result described above.
    """

    @wraps(func)
    def wrapper(self: "BaseLoader", *args: Any, **kwargs: Any) -> Any:
        """Return the cached result for identical arguments, else compute and store it.

            Args:
                None: No caller-supplied arguments.

            Returns:
                Any: Any: Result described above.
        """
        key = (func.__name__, repr(args), repr(sorted(kwargs.items())))
        if key not in self._cache:
            self._cache[key] = func(self, *args, **kwargs)
        value = self._cache[key]
        return value.copy() if isinstance(value, (pd.DataFrame, pd.Series)) else value

    return wrapper


def pct_change(current: float, reference: float) -> float:
    """Percentage change from reference to current (NaN-safe).

        Args:
            current (float): Value used to control or describe current for this operation.
            reference (float): Value used to control or describe reference for this operation.

        Returns:
            float: float: Result described above.
    """
    if reference in (0, None) or pd.isna(reference) or pd.isna(current):
        return float("nan")
    return (current / reference - 1.0) * 100.0


def to_number(series: pd.Series) -> pd.Series:
    """Convert strings like '1,234.5', '2.35%', '+12 bp' to floats (NaN if impossible).

        Args:
            series (pd.Series): Value used to control or describe series for this operation.

        Returns:
            pd.Series: Series containing the values described above.
    """
    cleaned = series.astype(str).str.replace(r"[,%+]|bp|\s", "", regex=True).str.replace("\u2212", "-", regex=False)
    return pd.to_numeric(cleaned, errors="coerce")


def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns ('a','b') -> 'a b'; drop 'Unnamed' fragments.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
    """
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [" ".join(str(p) for p in col if not str(p).startswith("Unnamed")).strip() for col in df.columns]
    return df


def drop_unnamed(df: pd.DataFrame) -> pd.DataFrame:
    """Drop empty 'Unnamed: n' helper columns that read_html creates.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
    """
    return df.loc[:, [c for c in df.columns if not str(c).startswith("Unnamed")]]


def cap_per_group(df: pd.DataFrame, group_col: str, n: int) -> pd.DataFrame:
    """Keep at most n rows per group, preserving order.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            group_col (str): Value used to control or describe group col for this operation.
            n (int): Value used to control or describe n for this operation.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
    """
    return df.groupby(group_col, sort=False, group_keys=False).head(n)


def seasonal_band(series: pd.Series, years: int = 5) -> pd.DataFrame:
    """Compare the current year with the previous `years` years, by ISO week.

        Returns columns: Week, Avg, Min, Max, Current (Avg/Min/Max over the prior years).

        Args:
            series (pd.Series): Value used to control or describe series for this operation.
            years (int, optional): Value used to control or describe years for this operation. Defaults to 5.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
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
        """Apply setting overrides; unknown names raise so typos are caught early.

            Args:
                None: No caller-supplied arguments.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        self._cache: Dict[Any, Any] = {}
        for name, value in settings.items():
            if not name.isupper() or not hasattr(type(self), name):
                raise AttributeError(f"{type(self).__name__} has no setting '{name}'")
            setattr(self, name, value)

    @classmethod
    def from_config(cls, config: Any, **kwargs: Any) -> "BaseLoader":
        """Build a loader taking every matching UPPER_CASE attribute from a config module/object.

            Args:
                config (Any): Value used to control or describe config for this operation.

            Returns:
                'BaseLoader': 'BaseLoader': Result described above.
        """
        settings = {n: getattr(config, n) for n in dir(cls) if n.isupper() and hasattr(config, n)}
        return cls(**kwargs, **settings)

    def _api_key(self) -> str:
        """Return the API key (explicit setting, else environment variable); raises MissingApiKey if neither is set.

            Args:
                None: No caller-supplied arguments.

            Returns:
                str: Text result described above.
        """
        key = self.API_KEY or (os.environ.get(self.API_KEY_ENV, "") if self.API_KEY_ENV else "")
        if not key:
            raise MissingApiKey(
                f"{type(self).__name__}: set the environment variable {self.API_KEY_ENV or 'API_KEY'} (see .env.example)"
            )
        return key

    def clear_cache(self) -> None:
        """Forget all memoised downloads of this loader.

            Args:
                None: No caller-supplied arguments.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        self._cache.clear()

    def http_get(self, url: str, **kwargs: Any) -> requests.Response:
        """GET with the configured headers and timeout; raises on HTTP errors unless check=False.

            Args:
                url (str): HTTP or feed URL to request.

            Returns:
                requests.Response: requests.Response: Result described above.
        """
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
        """pandas.read_html via requests (sends a User-Agent); raises if the page has no <table>.

            Args:
                url (str): HTTP or feed URL to request.

            Returns:
                List[pd.DataFrame]: DataFrame containing the values and columns described above.
        """
        html = self.http_get(url).text
        if "<table" not in html:
            raise RuntimeError(f"No <table> in {url} (page is probably rendered with JavaScript)")
        return pd.read_html(StringIO(html))

    def read_csv_url(self, url: str, **kwargs: Any) -> pd.DataFrame:
        """pandas.read_csv via requests.

            Args:
                url (str): HTTP or feed URL to request.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
    ENERGY_BIAS_CURVE_MARKETS = {
        "WTI Crude (USD/bbl)": "Crude Oil (WTI)",
        "Henry Hub Gas (USD/MMBtu)": "Nat. Gas (Henry Hub)",
    }
    ENERGY_BIAS_POSITIONING_MARKETS = {
        "Brent Crude (USD/bbl)": "Brent (NYMEX)",
        "WTI Crude (USD/bbl)": "WTI (NYMEX)",
        "Henry Hub Gas (USD/MMBtu)": "Henry Hub (NYMEX)",
        "Heating Oil (USD/gal)": "NY Harbor ULSD",
        "RBOB Gasoline (USD/gal)": "RBOB Gasoline",
    }
    ENERGY_BIAS_STORAGE_SERIES = {
        "Brent Crude (USD/bbl)": "US Crude Stocks ex SPR",
        "WTI Crude (USD/bbl)": "US Crude Stocks ex SPR",
        "Henry Hub Gas (USD/MMBtu)": "US Natural Gas Storage (L48)",
    }
    FACTOR_HISTORY_DAYS = 1900
    FACTOR_TICKERS = {
        "Small cap": "IWM", "Large cap": "IVV", "Momentum": "MTUM", "Value": "VLUE",
        "Quality": "QUAL", "Low volatility": "USMV", "Profitability": "SPHQ",
        "Broad market (benchmark)": "SPY",
    }
    CONDOR_OPTIONS_URL = "https://condoredge.com/api/options-surfaces/commodities"
    BIAS_BACKTEST_DAYS = 800
    BIAS_BACKTEST_COST_BPS = 2.0
    BIAS_BACKTEST_HORIZONS: List[int] = [5, 20]
    CONTRACT_LIQUIDITY_MONTHS = 12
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
        """Daily (adjusted) closes, one column per ticker, regardless of yfinance version.

            Args:
                tickers (List[str]): Value used to control or describe tickers for this operation.
                start (pd.Timestamp): Inclusive beginning of the requested date or time range.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                ticker_dict (Dict[str, str]): Mapping from display names to Yahoo Finance ticker symbols.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
                """Last close at least `days` calendar days before the latest close.

                    Args:
                        days (int): Number of trailing calendar days to include in the requested history.

                    Returns:
                        float: float: Result described above.
                """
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
        """Yahoo tickers (e.g. CLF27.NYM) for all contracts from next month on, for `years` years.

            Args:
                root (str): Value used to control or describe root for this operation.
                years (int): Value used to control or describe years for this operation.
                months (Optional[Dict[str, str]], optional): Value used to control or describe months for this operation. Defaults to None.

            Returns:
                List[str]: List of output flowables or records described above.
        """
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
        """Latest and prior-week closes per futures contract with expiry month.

            Args:
                root (str): Value used to control or describe root for this operation.
                label (str): Display label assigned to the returned series or section.
                years (Optional[int], optional): Value used to control or describe years for this operation. Defaults to None.
                months (Optional[Dict[str, str]], optional): Value used to control or describe months for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Daily closes for the last `days` calendar days; columns = display names, forward-filled.

            Args:
                ticker_dict (Dict[str, str]): Mapping from display names to Yahoo Finance ticker symbols.
                days (int): Number of trailing calendar days to include in the requested history.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        start = pd.Timestamp.now().normalize() - pd.Timedelta(days=days)
        close = self._download_close(list(ticker_dict.values()), start=start)
        close = close.rename(columns={t: n for n, t in ticker_dict.items()})
        return close.ffill().dropna(how="all")

    def _download_ohlcv(self, tickers: List[str], start: pd.Timestamp) -> pd.DataFrame:
        """Daily OHLCV closes and volumes for individual contracts, flattened to ticker columns.

            Args:
                tickers (List[str]): Yahoo Finance ticker symbols.
                start (pd.Timestamp): Inclusive beginning of the requested date or time range.

            Returns:
                pd.DataFrame: Columns '<ticker> Close' and '<ticker> Volume' where available.
        """
        data = yf.download(tickers, start=start, auto_adjust=True, progress=False, group_by="column", threads=True)
        if data is None or len(getattr(data, "columns", [])) == 0:
            return pd.DataFrame()
        index = pd.to_datetime(data.index)
        if getattr(index, "tz", None) is not None:
            index = index.tz_localize(None)
        out = pd.DataFrame(index=index)
        for ticker in tickers:
            close = pd.Series(dtype=float)
            volume = pd.Series(dtype=float)
            if isinstance(data.columns, pd.MultiIndex):
                if (ticker, "Close") in data.columns or ("Close", ticker) in data.columns:
                    key = (ticker, "Close") if (ticker, "Close") in data.columns else ("Close", ticker)
                    close = data[key]
                if (ticker, "Volume") in data.columns or ("Volume", ticker) in data.columns:
                    key = (ticker, "Volume") if (ticker, "Volume") in data.columns else ("Volume", ticker)
                    volume = data[key]
            elif len(tickers) == 1 and ticker == tickers[0]:
                if "Close" in data.columns:
                    close = data["Close"]
                if "Volume" in data.columns:
                    volume = data["Volume"]
            if close.empty:
                continue
            out[f"{ticker} Close"] = pd.to_numeric(close, errors="coerce").reindex(index).values
            out[f"{ticker} Volume"] = (
                pd.to_numeric(volume, errors="coerce").reindex(index).values if not volume.empty else np.nan
            )
        return out

    def get_contract_liquidity(
        self, root: str, label: str, months: Optional[int] = None
    ) -> pd.DataFrame:
        """Listed-month liquidity state from Yahoo individual contracts: price, volume, share, expiry proxy.

        Open interest is not exposed by Yahoo for these tickers and is returned as NaN;
        EQ curves supply OI for TTF/EUA/EEX in get_settlement_liquidity().

            Args:
                root (str): Yahoo futures root (CL, BZ, NG).
                label (str): Display label assigned to the returned rows.
                months (Optional[int], optional): Number of listed months to include. Defaults to CONTRACT_LIQUIDITY_MONTHS.

            Returns:
                pd.DataFrame: Contract, Expiry, Settlement proxy Close, Volume (latest day), Volume 5d avg, Share %, Rank.
        """
        months = int(months or self.CONTRACT_LIQUIDITY_MONTHS)
        tickers = self.get_futures_tickers(root, 3)[:months]
        if not tickers:
            return pd.DataFrame(columns=["Market", "Contract", "Expiry", "Close", "Volume", "Volume 5d avg", "Share %", "Rank", "Open Interest"])
        frame = self._download_ohlcv(tickers, start=pd.Timestamp.now().normalize() - pd.Timedelta(days=45))
        code_to_month = {code: i for i, code in enumerate(self.FUT_MONTH_DICT.values(), start=1)}
        rows: List[Dict[str, Any]] = []
        volumes: Dict[str, float] = {}
        for ticker in tickers:
            close_col, vol_col = f"{ticker} Close", f"{ticker} Volume"
            if close_col not in frame:
                continue
            s = frame[close_col].dropna()
            v = frame[vol_col].dropna() if vol_col in frame else pd.Series(dtype=float)
            if s.empty:
                continue
            stem = ticker.split(".")[0]
            year, code = 2000 + int(stem[-2:]), stem[-3]
            month_no = code_to_month.get(code, 1)
            expiry = pd.Timestamp(year=year, month=month_no, day=1)
            latest_vol = float(v.iloc[-1]) if not v.empty else np.nan
            volumes[ticker] = latest_vol if pd.notna(latest_vol) else 0.0
            rows.append(
                {
                    "Market": label,
                    "Contract": ticker.split(".")[0],
                    "Expiry": expiry,
                    "Close": float(s.iloc[-1]),
                    "Volume": latest_vol,
                    "Volume 5d avg": float(v.tail(5).mean()) if not v.empty else np.nan,
                    "Open Interest": np.nan,
                }
            )
        total = sum(volumes.values())
        rows.sort(key=lambda r: (r["Expiry"]))
        for rank, row in enumerate(rows, start=1):
            row["Share %"] = (row["Volume"] / total * 100) if total and pd.notna(row["Volume"]) else np.nan
            row["Rank"] = rank
        return pd.DataFrame(rows)

    @cached
    def get_bias_backtest(
        self, ticker_dict: Dict[str, str], days: Optional[int] = None
    ) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Walk-forward validation of the bias scorecard's trend core (2x trend sub-score only).

        The full scorecard also uses curve/storage/positioning inputs that cannot be
        reconstructed historically without look-ahead in this project; this backtest
        therefore evaluates the tradable trend rule exactly as coded in get_energy_bias:
        Long when price > 50d MA and 30d momentum > 0, Short when both < 0, else Flat.
        Signals use the prior close, earn the next close-to-close return, and pay
        BIAS_BACKTEST_COST_BPS whenever the position changes.

            Args:
                ticker_dict (Dict[str, str]): Mapping from display names to Yahoo Finance ticker symbols.
                days (Optional[int], optional): Calendar days of Yahoo history. Defaults to BIAS_BACKTEST_DAYS.

            Returns:
                Tuple[pd.DataFrame, pd.DataFrame]: (per-instrument stats, daily net strategy returns by instrument).
        """
        days = int(days or self.BIAS_BACKTEST_DAYS)
        prices = self.get_price_history(ticker_dict, days).dropna(axis=1, how="all")
        horizons = [int(h) for h in self.BIAS_BACKTEST_HORIZONS]
        stats_rows: List[Dict[str, Any]] = []
        pnl_columns: Dict[str, pd.Series] = {}
        cost = float(self.BIAS_BACKTEST_COST_BPS) / 10000.0
        for name, series in prices.items():
            s = series.dropna().sort_index()
            if len(s) < 80:
                continue
            ma50 = s.rolling(50).mean()
            momentum = s.pct_change(30, fill_method=None) * 100
            signal = pd.Series(0.0, index=s.index)
            signal[(s > ma50) & (momentum > 0)] = 1.0
            signal[(s < ma50) & (momentum < 0)] = -1.0
            position = signal.shift(1).fillna(0.0)
            gross = position * s.pct_change(fill_method=None)
            trades = position.diff().abs().fillna(position.abs())
            net = gross - trades * cost
            pnl_columns[name] = net
            active = position != 0
            wins = (net[active] > 0)
            wealth = (1 + net.fillna(0)).cumprod()
            drawdown = wealth / wealth.cummax() - 1
            row: Dict[str, Any] = {
                "Instrument": name,
                "Sample": f"{s.index[0]:%Y-%m-%d}..{s.index[-1]:%Y-%m-%d}",
                "Obs": len(s),
                "Active days": int(active.sum()),
                "Long days": int((position > 0).sum()),
                "Short days": int((position < 0).sum()),
                "Hit rate %": wins.mean() * 100 if active.any() else np.nan,
                "Avg active %": net[active].mean() * 100 if active.any() else np.nan,
                "Cum. net %": (wealth.iloc[-1] - 1) * 100,
                "Max DD %": drawdown.min() * 100,
                "Trades": int((trades > 0).sum()),
            }
            for horizon in horizons:
                forward = s.shift(-horizon) / s - 1
                aligned = position * forward
                hit = aligned[active] > 0
                row[f"Fwd {horizon}d hit %"] = hit.mean() * 100 if active.any() else np.nan
                row[f"Fwd {horizon}d avg %"] = aligned[active].mean() * 100 if active.any() else np.nan
            stats_rows.append(row)
        stats = pd.DataFrame(stats_rows)
        pnl = pd.DataFrame(pnl_columns).sort_index()
        return stats, pnl

    def get_rebased_prices(self, ticker_dict: Dict[str, str], days: Optional[int] = None) -> pd.DataFrame:
        """Long frame (Date, Instrument, Index) with every series rebased to 100 at the window start.

            Args:
                ticker_dict (Dict[str, str]): Mapping from display names to Yahoo Finance ticker symbols.
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if days is None:
            days = self.ENERGY_REBASE_DAYS
        hist = self.get_price_history(ticker_dict, days).dropna(axis=1, how="all")
        rebased = hist / hist.bfill().iloc[0] * 100
        return rebased.reset_index(names="Date").melt("Date", var_name="Instrument", value_name="Index").dropna()

    def get_factor_olympics(self, days: Optional[int] = None) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Return five-year adjusted-price indices and return/risk rankings for configured factor ETF proxies.

            Args:
                days (Optional[int]): Calendar days of adjusted-price history to request. Defaults to FACTOR_HISTORY_DAYS.

            Returns:
                Tuple[pd.DataFrame, pd.DataFrame]: Long history (Date, Factor, Index) and a summary ranked by YTD return.
        """
        days = self.FACTOR_HISTORY_DAYS if days is None else days
        tickers = self.FACTOR_TICKERS
        prices = self.get_price_history(tickers, days).dropna(axis=1, how="all")
        if prices.empty:
            return pd.DataFrame(columns=["Date", "Factor", "Index"]), pd.DataFrame()
        history = (prices / prices.bfill().iloc[0] * 100).reset_index(names="Date")
        long_history = history.melt("Date", var_name="Factor", value_name="Index").dropna()
        today = prices.index[-1]
        year_start = pd.Timestamp(today.year, 1, 1)
        rows = []
        for factor, series in prices.items():
            s = series.dropna()
            if len(s) < 2:
                continue
            returns = s.pct_change().dropna()
            prior_year = s[s.index < year_start]
            start_ytd = prior_year.iloc[-1] if not prior_year.empty else s.iloc[0]
            start_1m = s[s.index <= today - pd.DateOffset(months=1)]
            start_3y = s[s.index <= today - pd.DateOffset(years=3)]
            start_5y = s[s.index <= today - pd.DateOffset(years=5)]
            normalized = s / s.iloc[0]
            row = {
                "Factor": factor,
                "1M": s.iloc[-1] / start_1m.iloc[-1] - 1 if not start_1m.empty else np.nan,
                "3M": s.iloc[-1] / s[s.index <= today - pd.DateOffset(months=3)].iloc[-1] - 1
                if not s[s.index <= today - pd.DateOffset(months=3)].empty else np.nan,
                "YTD": s.iloc[-1] / start_ytd - 1,
                "1Y": s.iloc[-1] / s[s.index <= today - pd.DateOffset(years=1)].iloc[-1] - 1
                if not s[s.index <= today - pd.DateOffset(years=1)].empty else np.nan,
                "3Y ann.": (s.iloc[-1] / start_3y.iloc[-1]) ** (1 / 3) - 1 if not start_3y.empty else np.nan,
                "5Y ann.": (s.iloc[-1] / start_5y.iloc[-1]) ** (1 / 5) - 1 if not start_5y.empty else np.nan,
                "Max DD": (normalized / normalized.cummax() - 1).min(),
                "Volatility": returns.tail(252).std() * np.sqrt(252),
            }
            rows.append(row)
        summary = pd.DataFrame(rows).sort_values("YTD", ascending=False).reset_index(drop=True)
        return long_history, summary

    def get_energy_spreads(self, days: Optional[int] = None) -> pd.DataFrame:
        """Daily spread series: 3-2-1 crack (USD/bbl), Brent-WTI (USD/bbl), TTF-Henry Hub (USD/MMBtu).

            3-2-1 crack = (2 x RBOB + 1 x heating oil) x 42 gal/bbl - 3 x WTI, divided by 3.

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
    def get_options_vol_detail(self, assets: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
        """Full CondorEdge payloads keyed by asset (tenors, smile, cones, OI fields).

            Args:
                assets (Optional[Sequence[str]], optional): CondorEdge asset keys. Defaults to WTI, Brent, NG.

            Returns:
                Dict[str, Dict[str, Any]]: Asset key -> parsed payload (only successful responses).
        """
        wanted = list(assets or ["WTI", "BRENT", "NATGAS"])
        payloads: Dict[str, Dict[str, Any]] = {}
        for asset in wanted:
            try:
                payload = self.http_get(
                    f"{self.CONDOR_OPTIONS_URL}?asset={asset}", headers={"User-Agent": "Mozilla/5.0"}
                ).json()
            except Exception as exc:  # noqa: BLE001 - one asset may be unavailable
                logger.warning("CondorEdge vol detail '%s' unavailable: %s", asset, exc)
                continue
            if isinstance(payload, dict) and payload.get("status") == "ok":
                payloads[asset] = payload
        if not payloads:
            raise RuntimeError("no options vol detail returned")
        return payloads

    @cached
    def get_options_vol_surface(self, assets: Optional[Sequence[str]] = None) -> pd.DataFrame:
        """Options-implied vol snapshot (CondorEdge free feed): 30d ATM IV, 25D skew, expected 1d move.

            Args:
                assets (Optional[Sequence[str]], optional): CondorEdge asset keys. Defaults to WTI, Brent, NG.

            Returns:
                pd.DataFrame: Asset, ATM IV 30d %, 25D skew (pp), IV front %, IV back %, Expected 1d %, freshness.
        """
        wanted = list(assets or ["WTI", "BRENT", "NATGAS"])
        rows: List[Dict[str, Any]] = []
        for asset in wanted:
            try:
                payload = self.http_get(
                    f"{self.CONDOR_OPTIONS_URL}?asset={asset}", headers={"User-Agent": "Mozilla/5.0"}
                ).json()
            except Exception as exc:  # noqa: BLE001 - one asset may be unavailable
                logger.warning("CondorEdge vol surface '%s' unavailable: %s", asset, exc)
                continue
            if not isinstance(payload, dict) or payload.get("status") != "ok":
                continue
            observed = (payload.get("freshness_meta") or {}).get("observed_at_utc", "")
            observed_ts = pd.to_datetime(observed, errors="coerce", utc=True)
            as_of = observed_ts.strftime("%d %b %H:%M") if pd.notna(observed_ts) else str(observed)[:16]
            rows.append(
                {
                    "Asset": payload.get("short_label", asset),
                    "ATM IV 30d %": payload.get("atm_iv_30d_pct"),
                    "25D skew (pp)": payload.get("rr_25d_pct"),
                    "IV front %": payload.get("iv_front_pct"),
                    "IV back %": payload.get("iv_back_pct"),
                    "Expected 1d %": payload.get("expected_1d_pct"),
                    "As of (UTC)": as_of,
                }
            )
        if not rows:
            raise RuntimeError("no options vol surface returned")
        return pd.DataFrame(rows)

    def get_market_risk_table(self, ticker_dict: Dict[str, str]) -> pd.DataFrame:
        """Per instrument: price, 20d realised vol (annualised), its 2y percentile, 52w range position, 50d MA gap.

            Args:
                ticker_dict (Dict[str, str]): Mapping from display names to Yahoo Finance ticker symbols.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Correlation of daily returns of the configured energy instruments.

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if days is None:
            days = self.CORRELATION_DAYS
        px_hist = self.get_price_history(self.CORRELATION_TICKERS, days + 30).ffill()
        return px_hist.pct_change().dropna().tail(days).corr()

    def get_curve_structure(self, curves: Dict[str, pd.DataFrame]) -> pd.DataFrame:
        """Term-structure summary: front price, spread to M3/M6/M12 and annualised 12M roll, shape label.

            Args:
                curves (Dict[str, pd.DataFrame]): Mapping from display labels to vendor curve names or search phrases.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

    def get_energy_bias(
        self,
        performance: pd.DataFrame,
        risk: pd.DataFrame,
        curves: Optional[pd.DataFrame] = None,
        positioning: Optional[pd.DataFrame] = None,
        storage: Optional[pd.DataFrame] = None,
    ) -> pd.DataFrame:
        """Rule-based directional bias per energy future from trend, curve, storage and positioning.

        Sub-scores are +1 (long), 0 (neutral / mixed) or -1 (short), or NaN when an input is
        unavailable for an instrument: trend needs the 50-day MA gap and 30-day momentum to
        agree; the curve counts backwardation as long and contango as short; low storage
        versus its 5-year average counts as long; crowded managed-money positioning
        (3-year percentile at or above 90 / at or below 10) counts against the crowd.
        Score = 2*trend + curve + fundamental + positioning; score >= 2 is Long,
        <= -2 is Short, otherwise Neutral. Conviction counts aligned sub-scores.

            Args:
                performance (pd.DataFrame): Output of get_performance_table, indexed by instrument.
                risk (pd.DataFrame): Output of get_market_risk_table, with an Instrument column.
                curves (Optional[pd.DataFrame], optional): Output of get_curve_structure, or None.
                positioning (Optional[pd.DataFrame], optional): CFTC positioning summary, or None.
                storage (Optional[pd.DataFrame], optional): EIA summary indexed by series, or None.

            Returns:
                pd.DataFrame: Instrument, price, bias, conviction, score and the four sub-scores.
        """
        risk_by = risk.set_index("Instrument") if risk is not None and not risk.empty else pd.DataFrame()
        curves_by = curves.set_index("Market") if curves is not None and not curves.empty else pd.DataFrame()
        positioning_by = (
            positioning.set_index("Market") if positioning is not None and not positioning.empty else pd.DataFrame()
        )

        def subscore_trend(name: str) -> float:
            """Trend sub-score from the 50-day MA gap and 30-day momentum.

            Args:
                name (str): Instrument display name.

            Returns:
                float: +1, 0, -1, or NaN when neither input is available.
            """
            vs_ma = np.nan
            momentum = np.nan
            if name in risk_by.index and "vs 50d MA %" in risk_by.columns:
                vs_ma = float(risk_by.loc[name, "vs 50d MA %"])
            if name in performance.index and "30-Day %" in performance.columns:
                momentum = float(performance.loc[name, "30-Day %"])
            if pd.notna(vs_ma) and pd.notna(momentum):
                if vs_ma > 0 and momentum > 0:
                    return 1.0
                if vs_ma < 0 and momentum < 0:
                    return -1.0
                return 0.0
            if pd.notna(vs_ma):
                return float(np.sign(vs_ma))
            if pd.notna(momentum):
                return float(np.sign(momentum))
            return np.nan

        rows: List[Dict[str, Any]] = []
        for name in performance.index:
            curve_score = np.nan
            curve_label = self.ENERGY_BIAS_CURVE_MARKETS.get(str(name))
            if curve_label and curve_label in curves_by.index and "Shape (M12)" in curves_by.columns:
                shape = str(curves_by.loc[curve_label, "Shape (M12)"])
                curve_score = 1.0 if shape == "Backwardation" else -1.0 if shape == "Contango" else 0.0
            fundamental_score = np.nan
            storage_label = self.ENERGY_BIAS_STORAGE_SERIES.get(str(name))
            if storage is not None and storage_label and storage_label in storage.index and "vs 5y avg %" in storage.columns:
                deviation = float(storage.loc[storage_label, "vs 5y avg %"])
                if pd.notna(deviation):
                    fundamental_score = 1.0 if deviation < -2 else -1.0 if deviation > 2 else 0.0
            positioning_score = np.nan
            positioning_label = self.ENERGY_BIAS_POSITIONING_MARKETS.get(str(name))
            if positioning_label and positioning_label in positioning_by.index and "3y percentile" in positioning_by.columns:
                percentile = float(positioning_by.loc[positioning_label, "3y percentile"])
                if pd.notna(percentile):
                    positioning_score = -1.0 if percentile >= 90 else 1.0 if percentile <= 10 else 0.0
            subscores = {
                "Trend": subscore_trend(str(name)),
                "Curve": curve_score,
                "Fundamental": fundamental_score,
                "Positioning": positioning_score,
            }
            score = int(
                sum(weight * (0.0 if pd.isna(value) else float(value)) for value, weight in zip(subscores.values(), (2, 1, 1, 1)))
            )
            bias = "Long" if score >= 2 else "Short" if score <= -2 else "Neutral"
            aligned = 0
            if bias != "Neutral":
                direction = 1.0 if bias == "Long" else -1.0
                aligned = sum(1 for value in subscores.values() if pd.notna(value) and float(np.sign(value)) == direction)
            conviction = "—" if bias == "Neutral" else "High" if aligned >= 3 else "Medium" if aligned == 2 else "Low"
            price = float(performance.loc[name, "Price"]) if "Price" in performance.columns and pd.notna(performance.loc[name, "Price"]) else np.nan
            rows.append(
                {
                    "Instrument": str(name),
                    "Price": price,
                    "Bias": bias,
                    "Conviction": conviction,
                    "Score": score,
                    **subscores,
                }
            )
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
    CENTRAL_BANK_FRED_SERIES = {
        "United Kingdom (BoE)": "IRSTCI01GBM156N",
        "Japan (BoJ)": "IRSTCI01JPM156N",
        "Switzerland (SNB)": "IRSTCI01CHM156N",
        "Canada (BoC)": "IRSTCI01CAM156N",
        "Norway (Norges Bank)": "IRSTCI01NOM156N",
    }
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
    EVENT_RISK_DAYS = 7
    ENERGY_EVENT_KEYWORDS: List[str] = [
        "crude", "oil", "gas", "gasoline", "distillate", "eia", "opec",
        "baker hughes", "rig", "energy", "refinery", "heating", "hydrogen",
    ]
    US_HOLIDAY_DATES: List[str] = [
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19",
        "2026-07-03", "2026-09-07", "2026-10-12", "2026-11-11", "2026-11-26",
        "2026-11-27", "2026-12-24", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-06-18",
        "2027-07-05", "2027-09-06", "2027-10-11", "2027-11-11", "2027-11-25",
        "2027-11-26", "2027-12-24", "2027-12-31",
    ]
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
    ECB_CISS_URL = "https://data-api.ecb.europa.eu/service/data/CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX"
    ECB_CISS_FALLBACK_URL = "https://api.db.nomics.world/v22/series/ECB/CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX"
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
        """Policy rates of the major central banks: BIS data portal, with a FRED fallback.

        The BIS SDMX API (stats.bis.org) is the primary source. If it is unreachable
        (it returned HTTP 503 in Dec 2026), the US and euro-area rows fall back to
        exact FRED policy series (fed funds target midpoint, ECB deposit facility)
        and the remaining banks to IMF 3-month interbank rates on FRED.

            Columns: Central bank, Rate %, Previous %, Change (bp), Last change, Latest observation.

            Args:
                areas (Optional[Dict[str, str]], optional): Market areas to include in the request. Defaults to None.
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if areas is None:
            areas = self.CENTRAL_BANK_AREAS
        if days is None:
            days = self.CENTRAL_BANK_HISTORY_DAYS
        start = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        codes = "+".join(areas.values())
        try:
            raw = self.read_csv_url(f"{self.BIS_URL}/D.{codes}?startPeriod={start}&format=csv")
            raw["TIME_PERIOD"] = pd.to_datetime(raw["TIME_PERIOD"])
        except Exception as exc:  # noqa: BLE001 - BIS outage: fall back to FRED policy series
            logger.warning("BIS central-bank rates unavailable (%s); using FRED fallback", exc)
            return self._central_bank_rates_fred(areas, days)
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

    def _central_bank_rates_fred(
        self, areas: Dict[str, str], days: int
    ) -> pd.DataFrame:
        """Policy-rate table from FRED series (BIS fallback): exact US/EUR, IMF 3M interbank elsewhere.

            Args:
                areas (Dict[str, str]): Market areas to include (labels as in CENTRAL_BANK_AREAS).
                days (int): Number of trailing calendar days to request.

            Returns:
                pd.DataFrame: Same columns as get_central_bank_rates.
            """
        start = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        series_by_name: Dict[str, pd.Series] = {}
        if "United States (Fed)" in areas:
            upper = self.get_fred_series("DFEDTARU", start)
            lower = self.get_fred_series("DFEDTARL", start)
            series_by_name["United States (Fed)"] = (upper + lower) / 2.0
        if "Euro area (ECB)" in areas:
            series_by_name["Euro area (ECB)"] = self.get_fred_series("ECBDFR", start)
        for name, series_id in self.CENTRAL_BANK_FRED_SERIES.items():
            if name in areas:
                try:
                    series_by_name[name] = self.get_fred_series(series_id, start)
                except Exception as exc:  # noqa: BLE001 - one missing series must not kill the fallback table
                    logger.warning("FRED fallback series %s unavailable: %s", series_id, exc)
        rows = []
        for name in areas:
            s = series_by_name.get(name)
            if s is None or s.empty:
                continue
            s = s.sort_index()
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
        """Sovereign long-term ratings (S&P, Fitch, Moody's) with outlooks, parsed from Wikipedia's rating lists.

            Args:
                countries (Optional[List[str]], optional): Value used to control or describe countries for this operation. Defaults to None.
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                series_id (str): Value used to control or describe series id for this operation.
                start (Optional[str], optional): Inclusive beginning of the requested date or time range. Defaults to None.

            Returns:
                pd.Series: Series containing the values described above.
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
        """Corporate credit spreads (option-adjusted, in bp) with 1W / 1M change and the 1-year percentile.

            Args:
                series (Optional[Dict[str, str]], optional): Value used to control or describe series for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if series is None:
            series = self.FRED_CREDIT_SERIES
        start = (pd.Timestamp.now() - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
        rows = []
        for label, sid in series.items():
            s = self.get_fred_series(sid, start) * 100
            last = s.iloc[-1]

            def ago(days: int) -> float:
                """Value `days` before the latest observation.

                    Args:
                        days (int): Number of trailing calendar days to include in the requested history.

                    Returns:
                        float: float: Result described above.
                """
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
        """Name the curve shape from a spread in bp (Normal / Flat / Inverted).

            Args:
                basis_points (float): Value used to control or describe basis points for this operation.

            Returns:
                str: Text result described above.
        """
        if basis_points < -self.CURVE_FLAT_BP:
            return "Inverted"
        return "Flat" if basis_points <= self.CURVE_FLAT_BP else "Normal"

    @cached
    def get_curve_formations(self) -> pd.DataFrame:
        """Curve spreads (2s10s, 5s30s, 3m10y) in bp for the Euro AAA curve (ECB) and US Treasuries (FRED).

            Args:
                None: No caller-supplied arguments.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Upcoming macro releases from the TradingView calendar, filtered by importance.

            Args:
                start_date (pd.Timestamp): Value used to control or describe start date for this operation.
                countries (Optional[List[str]], optional): Value used to control or describe countries for this operation. Defaults to None.
                coming_days (Optional[int], optional): Value used to control or describe coming days for this operation. Defaults to None.
                include_importance (Optional[List[str]], optional): Value used to control or describe include importance for this operation. Defaults to None.
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

    def get_event_risk(
        self, start_date: pd.Timestamp, days: Optional[int] = None, keywords: Optional[Sequence[str]] = None
    ) -> pd.DataFrame:
        """Upcoming energy-relevant releases and expiries for the event-risk section.

        Weekly energy fixtures (EIA petroleum Wed 10:30 ET, EIA gas Thu 10:30 ET,
        CFTC Commitments of Traders Fri 15:30 ET, Baker Hughes rig count Fri
        13:00 ET) are generated from these rules and merged with the TradingView
        calendar's energy-relevant rows. WTI/Henry Hub last trading days follow
        the CME contract rules on US business days (Mon-Fri minus US holidays).

        Args:
            start_date (pd.Timestamp): Naive home-timezone start date of the horizon.
            days (Optional[int], optional): Horizon length in calendar days. Defaults to EVENT_RISK_DAYS.
            keywords (Optional[Sequence[str]], optional): Energy title keywords. Defaults to ENERGY_EVENT_KEYWORDS.

        Returns:
            pd.DataFrame: Rows sorted by datetime with Date, Time, Event, Group, Source, Imp columns.
        """
        horizon = int(days or self.EVENT_RISK_DAYS)
        words = list(keywords or self.ENERGY_EVENT_KEYWORDS)
        start = pd.Timestamp(start_date).normalize()
        rows: List[Dict[str, Any]] = []

        def add(moment: pd.Timestamp, event: str, group: str, imp: str = "**") -> None:
            """Append one event row inside the horizon.

            Args:
                moment (pd.Timestamp): Naive home-timezone event time.
                event (str): Event label.
                group (str): Group label (Energy fixture / Macro / Expiry).
                imp (str): Importance stars.

            Returns:
                None: None. Appends to the enclosing rows list.
            """
            if start <= moment < start + pd.Timedelta(days=horizon):
                rows.append(
                    {
                        "datetime": moment,
                        "Date": moment.strftime("%a %d %b"),
                        "Time": moment.strftime("%H:%M"),
                        "Event": event,
                        "Group": group,
                        "Source": "schedule",
                        "Imp": imp,
                    }
                )

        def at(day: pd.Timestamp, clock: str) -> pd.Timestamp:
            """Combine a date with an HH:MM clock text.

            Args:
                day (pd.Timestamp): Calendar date.
                clock (str): Time as HH:MM.

            Returns:
                pd.Timestamp: Naive datetime on that date.
            """
            return day + pd.Timedelta(hours=int(clock[:2]), minutes=int(clock[3:]))

        def us_business_day(day: pd.Timestamp) -> bool:
            """True for Mon-Fri days that are not US federal holidays (exchange_calendars CMES if present).

            Args:
                day (pd.Timestamp): Naive date to test.

            Returns:
                bool: Whether the day is a US business day.
            """
            if day.weekday() >= 5:
                return False
            try:
                import exchange_calendars as xcals

                calendar = xcals.get_calendar("CMES")
                return calendar.is_session(str(day.date()))
            except Exception:  # noqa: BLE001 - weekday fallback when the library is unavailable
                return day not in self.US_HOLIDAY_DATES

        fixtures = [
            (2, "EIA petroleum inventories", "16:30"),
            (3, "EIA natural gas storage", "16:30"),
            (4, "CFTC Commitments of Traders", "21:30"),
            (4, "Baker Hughes rig count", "19:00"),
        ]
        for offset in range(horizon + 7):
            day = start + pd.Timedelta(days=offset)
            for weekday, label, clock in fixtures:
                if day.weekday() == weekday:
                    add(at(day, clock), label, "Energy fixture")
        try:
            calendar_frame = self.get_economic_calendar(
                start_date=start, coming_days=horizon + 1, include_importance=["Top", "Middle"]
            )
        except Exception as exc:  # noqa: BLE001 - fixtures and expiries still work without the calendar feed
            logger.warning("Event risk: TradingView calendar unavailable: %s", exc)
            calendar_frame = pd.DataFrame()
        if not calendar_frame.empty and "Title" in calendar_frame.columns:
            pattern = r"\b(?:" + "|".join(words) + r")\b"
            for _, row in calendar_frame.iterrows():
                title = str(row["Title"])
                if not pd.Series([title]).str.contains(pattern, case=False, regex=True).iloc[0]:
                    continue
                lowered = title.lower()
                if "ex energy" in lowered or "ex food" in lowered:
                    continue  # e.g. 'PCE ex Food & Energy' has no energy-market content
                try:
                    moment = pd.to_datetime(f"{row['Date']} {row['Time']}", format="%d-%m-%y %H:%M")
                except (TypeError, ValueError):
                    continue
                add(moment, title, "Macro", str(row.get("Imp", "**") or "**"))
        for contract, label in (("CL", "WTI"), ("NG", "Henry Hub")):
            for month_offset in range(0, 3):
                base = start.to_period("M").asfreq("M") + month_offset
                if contract == "CL":
                    delivery = (base + 1).to_timestamp()
                    reference = (delivery - pd.offsets.MonthBegin(1)) + pd.Timedelta(days=24)
                    while not us_business_day(reference):
                        reference -= pd.Timedelta(days=1)
                    last_trading = reference
                    steps = 3
                else:
                    delivery = base.to_timestamp()
                    last_trading = delivery
                    steps = 3
                while steps > 0:
                    last_trading -= pd.Timedelta(days=1)
                    if us_business_day(last_trading):
                        steps -= 1
                add(at(last_trading, "23:00" if contract == "CL" else "20:30"), f"{label} last trading day", "Expiry", "***")
        events = pd.DataFrame(rows)
        if events.empty:
            return events
        events = (
            events.drop_duplicates(subset=["datetime", "Event"])
            .sort_values(["datetime", "Imp"], ascending=[True, False])
            .reset_index(drop=True)
        )
        return events

    def get_euribor_rates(self, url: Optional[str] = None) -> pd.DataFrame:
        """Current Euribor fixings.

            Args:
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if url is None:
            url = self.EURIBOR_URL
        return self.read_html_url(url)[0].rename(columns={"Unnamed: 0": ""})

    def get_german_bond_issuance(self, url: Optional[str] = None) -> pd.DataFrame:
        """Upcoming German federal securities auctions (Deutsche Finanzagentur).

            Columns: Tender (datetime), Type, ISIN, Volume (EUR), Coupon (%), Maturity.

            Args:
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

            Args:
                maturities (Optional[Sequence[str]], optional): Value used to control or describe maturities for this operation. Defaults to None.
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                Tuple[pd.DataFrame, pd.DataFrame]: DataFrame containing the values and columns described above.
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
            """Curve observed `days` before the latest date.

                Args:
                    days (int): Number of trailing calendar days to include in the requested history.

                Returns:
                    pd.Series: Series containing the values described above.
            """
            return px[px.index <= last_day - pd.Timedelta(days=days)].iloc[-1]

        wide = pd.DataFrame({"6M Ago": at(182), "1M Ago": at(30), "Last": px.iloc[-1]})
        wide = wide.loc[[f"SR_{m}" for m in maturities]].round(3)
        wide.index = [m for m in maturities]
        wide.index.name = "Gov. Bond Maturity"
        long = wide.reset_index().melt(id_vars="Gov. Bond Maturity", var_name="T Comp", value_name="Gov. Bond Yield")
        return (wide, long)

    @cached
    def get_ecb_stress_indicator(self, years: int = 5, url: Optional[str] = None) -> pd.DataFrame:
        """Daily euro-area New Composite Indicator of Systemic Stress (CISS) from the ECB.

            The indicator combines stress measures across financial intermediaries, money,
            equity, bond and foreign-exchange markets. Higher values indicate greater
            systemic stress; the series is an indicator, not a forecast.

            Args:
                years (int, optional): Number of trailing calendar years to retrieve. Defaults to 5.
                url (Optional[str], optional): ECB SDMX series URL override. Defaults to None.

            Returns:
                pd.DataFrame: Sorted observations with Date and CISS columns (index range 0–1).
            """
        if years <= 0:
            raise ValueError("years must be positive")
        if url is None:
            url = self.ECB_CISS_URL
        start = (pd.Timestamp.now().normalize() - pd.DateOffset(years=years)).strftime("%Y-%m-%d")
        source = "ECB Data Portal"
        try:
            response = self.http_get(
                f"{url}?startPeriod={start}&format=csvdata",
                headers={**self.HTTP_HEADERS, "Accept": "text/csv;version=2.0.0"},
            )
            raw = pd.read_csv(StringIO(response.text))
        except Exception as ecb_error:
            try:
                mirror = self.http_get(self.ECB_CISS_FALLBACK_URL, params={"observations": 1}).json()
                docs = mirror.get("series", {}).get("docs", [])
                if not docs or not docs[0].get("period"):
                    raise ValueError("DBnomics returned no CISS observations")
                series = docs[0]
                raw = pd.DataFrame({"TIME_PERIOD": series["period"], "OBS_VALUE": series["value"]})
                source = "DBnomics mirror of ECB data"
            except Exception as mirror_error:
                raise RuntimeError(
                    f"ECB CISS endpoint failed ({type(ecb_error).__name__}: {ecb_error}); "
                    f"fallback failed ({type(mirror_error).__name__}: {mirror_error})"
                ) from mirror_error
        if not {"TIME_PERIOD", "OBS_VALUE"}.issubset(raw.columns):
            raise ValueError("ECB CISS response is missing TIME_PERIOD or OBS_VALUE")
        out = raw[["TIME_PERIOD", "OBS_VALUE"]].rename(
            columns={"TIME_PERIOD": "Date", "OBS_VALUE": "CISS"}
        )
        out["Date"] = pd.to_datetime(out["Date"], errors="coerce")
        out["CISS"] = pd.to_numeric(out["CISS"], errors="coerce")
        out = out.dropna().sort_values("Date").reset_index(drop=True)
        out = out[out["Date"] >= pd.Timestamp(start)]
        if out.empty:
            raise ValueError("ECB CISS returned no valid observations")
        out.attrs["data_source"] = source
        return out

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

            Args:
                symbol (str): Value used to control or describe symbol for this operation.
                instrument_type (str): Value used to control or describe instrument type for this operation.
                end_date (pd.Timestamp): Value used to control or describe end date for this operation.
                years (Optional[int], optional): Value used to control or describe years for this operation. Defaults to None.
                base_url (Optional[str], optional): Value used to control or describe base url for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """Raw Eurex deliverable bonds + conversion factors (filter with util.filter_deliverable_bonds).

            Args:
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if url is None:
            url = self.EUREX_DELIVERABLE_BONDS_URL
        return self.read_csv_url(url, sep=";")

    def get_eurex_daily_stats(self, url: Optional[str] = None) -> pd.DataFrame:
        """Eurex traded contracts / open interest by product group; 'Total' is numeric.

            Args:
                url (Optional[str], optional): HTTP or feed URL to request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Create the loader. `market` supplies prices for the spark spread (a default one is created if omitted).

            Args:
                market (Optional['MarketDataLoader'], optional): Value used to control or describe market for this operation. Defaults to None.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        super().__init__(**settings)
        self.market = (
            market
            if market is not None
            else MarketDataLoader(
                HTTP_HEADERS=self.HTTP_HEADERS, HTTP_TIMEOUT=self.HTTP_TIMEOUT, TIMEZONE=self.TIMEZONE
            )
        )

    def _energy_charts(self, endpoint: str, **params: str) -> dict:
        """GET a JSON endpoint of the Energy-Charts API (throttled, retries on HTTP 429).

            Args:
                endpoint (str): Value used to control or describe endpoint for this operation.

            Returns:
                dict: dict: Result described above.
        """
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

            Args:
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 2.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 1.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
    def get_installed_power_transition(self) -> pd.DataFrame:
        """Monthly German wind, solar and battery capacity from Energy-Charts.

        Wind and solar capacities are reported in GW; battery energy capacity is in GWh.

        Returns:
            pd.DataFrame: Monthly observations with `Date`, technology capacity and monthly net changes.
        """
        data = self._energy_charts("installed_power", country=self.POWER_COUNTRY, time_step="monthly")
        dates = pd.to_datetime(data["time"], format="mixed")
        raw = {str(item["name"]).strip().casefold(): pd.Series(item["data"], index=dates, dtype="float")
               for item in (data.get("production_types") or [])}

        def find_series(*names: str) -> pd.Series:
            for name in names:
                if name.casefold() in raw:
                    return raw[name.casefold()]
            if any("battery" in key or "batteriespeicher" in key for key in raw):
                for key, series in raw.items():
                    if "battery" in key or "batteriespeicher" in key:
                        if any("battery" in name.casefold() or "batterie" in name.casefold() for name in names):
                            return series
            return pd.Series(np.nan, index=dates, dtype="float")

        solar = find_series("Solar", "Photovoltaics")
        wind_onshore = find_series("Wind onshore")
        wind_offshore = find_series("Wind offshore")
        battery = find_series("Battery storage", "Batteriespeicher (Kapazität)", "Battery storage capacity")
        out = pd.DataFrame({
            "Solar (GW)": solar,
            "Wind onshore (GW)": wind_onshore,
            "Wind offshore (GW)": wind_offshore,
            "Battery storage (GWh)": battery,
        })
        for col in ("Solar (GW)", "Wind onshore (GW)", "Wind offshore (GW)", "Battery storage (GWh)"):
            out[col.replace(" (", " monthly net (", 1)] = out[col].diff()
        out.index.name = "Date"
        return out.dropna(how="all").reset_index()

    @cached
    def get_renewable_capture_prices(self, days: int = 30) -> pd.DataFrame:
        """Wind and solar day-ahead capture prices and rates for the latest and prior windows.

        Capture price is the generation-weighted day-ahead price; capture rate is capture price divided by
        the unweighted average spot price in the same window.

        Args:
            days (int): Number of days in each comparison window.

        Returns:
            pd.DataFrame: One row per technology with capture prices, spot prices and capture rates.
        """
        now = pd.Timestamp.now().normalize()
        start = (now - pd.Timedelta(days=days * 2)).strftime("%Y-%m-%d")
        end = now.strftime("%Y-%m-%d")
        data = self._energy_charts("public_power", country=self.POWER_COUNTRY, start=start, end=end)
        idx = pd.to_datetime(data["unix_seconds"], unit="s", utc=True).tz_convert(self.TIMEZONE).tz_localize(None)
        raw = {item["name"]: pd.Series(item["data"], index=idx, dtype="float")
               for item in data.get("production_types", [])}
        generation = {
            "Wind": sum((raw[n] for n in ("Wind onshore", "Wind offshore") if n in raw), start=pd.Series(0.0, index=idx)),
            "Solar": raw.get("Solar", pd.Series(np.nan, index=idx)),
        }
        price = self.get_day_ahead_prices(days_back=days * 2, days_ahead=0).set_index("Time")["Price"]
        current_start = now - pd.Timedelta(days=days)
        windows = {"Latest": (current_start, now), "Prior": (now - pd.Timedelta(days=days * 2), current_start)}
        rows = []
        for technology, series in generation.items():
            gen_hourly = series.resample("h").mean()
            frame = pd.concat([gen_hourly.rename("Generation"), price.rename("Price")], axis=1).dropna()
            vals = {}
            for label, (lo, hi) in windows.items():
                part = frame[(frame.index >= lo) & (frame.index < hi) & (frame["Generation"] > 0)]
                capture = (part["Generation"] * part["Price"]).sum() / part["Generation"].sum() if not part.empty else np.nan
                spot = part["Price"].mean() if not part.empty else np.nan
                vals[label] = (capture, spot, capture / spot * 100 if spot else np.nan)
            latest, prior = vals["Latest"], vals["Prior"]
            rows.append({"Technology": technology, "Capture EUR/MWh": latest[0], "Spot avg EUR/MWh": latest[1],
                         "Capture rate %": latest[2], "Prior capture rate %": prior[2],
                         "Rate change pp": latest[2] - prior[2]})
        return pd.DataFrame(rows)

    @cached
    def get_power_fundamentals(self, days: Optional[int] = None) -> pd.DataFrame:
        """Hourly German price joined with load, wind+solar and residual load (GW).

            Columns: Time, Price, Load, Wind+Solar, Residual, RE share %.

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """Day-ahead statistics over rolling windows: average, p10, p90, max, negative hours, hours > 200.

            Args:
                price (pd.DataFrame): Value used to control or describe price for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

            Args:
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
    ESMA_COT_HISTORY_YEARS = 3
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
        """Weekly EIA series (converted to its display unit), indexed by week-ending date.

            Args:
                label (str): Display label assigned to the returned series or section.

            Returns:
                pd.Series: Series containing the values described above.
        """
        area, series, divisor, _ = self.EIA_SERIES[label]
        raw = self.http_get(self.EIA_URL.format(area=area, series=series)).content
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = pd.read_excel(BytesIO(raw), sheet_name="Data 1", header=2)
        s = pd.Series(df.iloc[:, 1].values, index=pd.to_datetime(df.iloc[:, 0])).dropna()
        return (s / divisor).rename(label)

    def get_eia_surprises(
        self, summary: pd.DataFrame, calendar: Optional[pd.DataFrame] = None
    ) -> pd.DataFrame:
        """Latest EIA print vs TradingView consensus (surprise = actual change minus forecast).

        The calendar's Forecast column holds the consensus weekly change (e.g. '-1.500M');
        the actual weekly change comes from the EIA summary's w/w column. Unit scaling
        (thousands vs millions) varies by series and is normalised per series below.

            Args:
                summary (pd.DataFrame): Output of get_eia_summary, with Series and w/w columns.
                calendar (Optional[pd.DataFrame], optional): TradingView calendar frame with Title/Forecast, or None.

            Returns:
                pd.DataFrame: Series, Actual change, Consensus, Surprise (all in display units).
        """
        if calendar is None or calendar.empty or "Title" not in calendar.columns or "Forecast" not in calendar.columns:
            return pd.DataFrame(columns=["Series", "Actual change", "Consensus", "Surprise"])
        patterns = {
            "US Crude Stocks ex SPR": ("crude oil stocks", 1.0),
            "US Motor Gasoline Stocks": ("gasoline stocks", 1.0),
            "US Distillate Stocks": ("distillate", 1.0),
            "US Natural Gas Storage (L48)": ("natural gas storage", 1.0),
        }
        by_title: Dict[str, float] = {}
        for _, row in calendar.iterrows():
            title = str(row.get("Title", "")).lower()
            value = to_number(pd.Series([row.get("Forecast", "")])).iloc[0]
            if pd.isna(value):
                continue
            for series_name, (needle, scale) in patterns.items():
                if needle in title:
                    by_title[series_name] = float(value) * scale
                    break
        rows = []
        summary_by = summary.set_index("Series") if not summary.empty and "Series" in summary.columns else pd.DataFrame()
        for series_name, consensus in by_title.items():
            if series_name not in summary_by.index or "w/w" not in summary_by.columns:
                continue
            actual = float(summary_by.loc[series_name, "w/w"])
            rows.append(
                {
                    "Series": series_name,
                    "Actual change": actual,
                    "Consensus": consensus,
                    "Surprise": actual - consensus,
                }
            )
        return pd.DataFrame(rows)

    def get_eia_summary(self) -> pd.DataFrame:
        """Latest weekly level, change vs previous week, and deviation from the 5-year average (same week).

            Args:
                None: No caller-supplied arguments.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                years (Optional[int], optional): Value used to control or describe years for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

    @cached
    def get_esma_energy_positioning(self, years: Optional[int] = None) -> pd.DataFrame:
        """Fetch ESMA weekly energy-derivative positions through the project ESMA client.

            The client fetches and normalizes weekly ESMA register reports. This method selects the
            non-risk-reducing ("Other") percentages, matches energy contracts by their names, and sums
            investment firms, funds, and other financial institutions into a financial positioning measure.

            Args:
                years (Optional[int], optional): Trailing calendar years of weekly history. Defaults to None,
                    which uses ESMA_COT_HISTORY_YEARS.

            Returns:
                pd.DataFrame: Weekly rows with Date, Market, MIC, Venue, Contract, Code, Financial Net % OI,
                    Commercial Net % OI and Operator Net % OI.
            """
        if years is None:
            years = self.ESMA_COT_HISTORY_YEARS
        if years <= 0:
            raise ValueError("years must be positive")
        from esma_weekly_holdings import EsmaWeeklyHoldings

        start = (pd.Timestamp.now().normalize() - pd.DateOffset(years=years)).date()
        end = pd.Timestamp.now().date()
        esma_session = requests.Session()
        esma_session.headers.update(self.HTTP_HEADERS)
        reports = EsmaWeeklyHoldings(
            session=esma_session, timeout=self.HTTP_TIMEOUT
        ).fetch_reports(start, end)
        columns = [
            "Date", "Market", "MIC", "Venue", "Contract", "Code",
            "Financial Net % OI", "Commercial Net % OI", "Operator Net % OI",
        ]
        if reports.empty:
            return pd.DataFrame(columns=columns)
        raw = reports.copy()
        # Older ESMA CSV layouts omit the trailing ``_0`` suffix on static fields.
        # The client normalizes both layouts, but retain these aliases for cached/custom frames.
        for source, target in {
            "wp_refdt": "report_date",
            "wp_pubdt": "publication_datetime",
            "tv_mic": "trading_venue_mic",
            "tv_name": "trading_venue",
            "wp_cednm": "contract_name",
            "wp_vpcode": "venue_product_code",
        }.items():
            if target not in raw and source in raw:
                raw[target] = raw[source]
        if "contract_name" not in raw:
            contract_fields = [column for column in raw.columns if str(column).startswith("wp_cednm")]
            if contract_fields:
                raw["contract_name"] = raw[contract_fields[0]]
        required = {"report_date", "contract_name"}
        if not required.issubset(raw.columns):
            raise ValueError(f"ESMA COT response missing fields: {sorted(required - set(raw.columns))}")
        energy_terms = (
            "electricity", "power", "gas", "natural", "oil", "crude", "brent", "gasoil",
            "diesel", "coal", "emission", "allowance", "carbon", "gasoline", "fuel",
        )
        contract_text = raw["contract_name"].fillna("").astype(str).str.lower()
        raw = raw[contract_text.str.contains("|".join(energy_terms), regex=True, na=False)].copy()
        mic = raw.get("trading_venue_mic", pd.Series("", index=raw.index)).fillna("").astype(str).str.upper()
        venue = raw.get("trading_venue", pd.Series("", index=raw.index)).fillna("").astype(str).str.upper()
        # XEER is the EEX regulated-market segment; older filings may use its
        # predecessor MIC XEEE. Include every delivery-country contract there.
        eex = mic.isin({"XEER", "XEEE"})
        raw = raw[eex].copy()
        if raw.empty:
            return pd.DataFrame(columns=columns)

        def net_for(prefixes: Sequence[str]) -> pd.Series:
            """Sum long-minus-short percentages for the requested trader classes."""
            net = pd.Series(0.0, index=raw.index)
            for prefix in prefixes:
                category = {
                    "ifi": "investment_firms",
                    "ifu": "investment_funds",
                    "oth": "other_financial_institutions",
                    "com": "commercial undertakings",
                    "ope": "operators_with_commercial_obligations",
                }[prefix]
                long_col = f"percentage_of_total_open_interest_{category}_other_long"
                short_col = f"percentage_of_total_open_interest_{category}_other_short"
                if long_col in raw:
                    net += pd.to_numeric(raw[long_col], errors="coerce").fillna(0.0)
                if short_col in raw:
                    net -= pd.to_numeric(raw[short_col], errors="coerce").fillna(0.0)
            return net

        categories = {
            "financial": ("investment_firms", "investment_funds", "other_financial_institutions"),
            "commercial": ("commercial undertakings",),
            "operator": ("operators_with_commercial_obligations",),
        }
        missing_groups = [
            group for group, names in categories.items()
            if not any(
                f"percentage_of_total_open_interest_{name}_other_{direction}" in raw
                for name in names for direction in ("long", "short")
            )
        ]
        if missing_groups:
            raise ValueError(
                "ESMA client did not return normalized Other-position percentage columns for: "
                + ", ".join(missing_groups)
            )

        out = pd.DataFrame(index=raw.index)
        out["Date"] = pd.to_datetime(raw["report_date"], errors="coerce", utc=True).dt.tz_localize(None)
        out["MIC"] = raw.get("trading_venue_mic", pd.Series("", index=raw.index)).fillna("")
        out["Venue"] = raw.get("trading_venue", pd.Series("", index=raw.index)).fillna("")
        out["Contract"] = raw["contract_name"].fillna("").astype(str)
        out["Code"] = raw.get("venue_product_code", pd.Series("", index=raw.index)).fillna("")
        out["Market"] = out.apply(
            lambda row: row["Contract"] + " (" + ", ".join(
                value for value in (row["Code"], row["MIC"]) if value
            ) + ")" if row["Code"] or row["MIC"] else row["Contract"],
            axis=1,
        )
        out["Financial Net % OI"] = net_for(("ifi", "ifu", "oth"))
        out["Commercial Net % OI"] = net_for(("com",))
        out["Operator Net % OI"] = net_for(("ope",))
        out = out.dropna(subset=["Date"])
        # An amended publication supersedes the older row for the same report date and contract.
        if "publication_datetime" in raw:
            out["_published"] = pd.to_datetime(raw.loc[out.index, "publication_datetime"], errors="coerce", utc=True)
        else:
            out["_published"] = pd.NaT
        out = out.sort_values("_published").drop_duplicates(["Date", "Market"], keep="last")
        return out[columns].sort_values(["Market", "Date"]).reset_index(drop=True)

    def get_positioning_summary(self, pos: pd.DataFrame) -> pd.DataFrame:
        """Latest managed-money net position, week-on-week change and 3-year percentile per market.

            Args:
                pos (pd.DataFrame): Value used to control or describe pos for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                label (str): Display label assigned to the returned series or section.
                years (Optional[int], optional): Value used to control or describe years for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """Hourly outlook (local time): Wind GW, Solar GW, Temperature C, Wind index %, Solar index %.

            Args:
                None: No caller-supplied arguments.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Daily table from the hourly outlook: Wind GWh, Wind avg GW, Solar GWh, Temperature C, Heating degree days.

            Args:
                hourly (Optional[pd.DataFrame], optional): Value used to control or describe hourly for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Page through one AGSI / ALSI query (size 300) and return the raw `data` rows; waits on HTTP 429.

            Args:
                base_url (str): Value used to control or describe base url for this operation.
                params (Dict[str, Any]): Value used to control or describe params for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Gas-day index of a GIE frame (the field is `gasDayStartedOn` in live payloads, `gasDayStart` in the manual).

            Args:
                df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.

            Returns:
                pd.DatetimeIndex: pd.DatetimeIndex: Result described above.
        """
        col = "gasDayStartedOn" if "gasDayStartedOn" in df else "gasDayStart"
        return pd.DatetimeIndex(pd.to_datetime(df[col]), name="Gas day")

    @staticmethod
    def _num(df: pd.DataFrame, column: str) -> pd.Series:
        """Numeric column, NaN when the platform does not deliver it.

            Args:
                df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
                column (str): Value used to control or describe column for this operation.

            Returns:
                pd.Series: Series containing the values described above.
        """
        if column not in df:
            return pd.Series(np.nan, index=df.index)
        return pd.to_numeric(df[column], errors="coerce")

    @staticmethod
    def _nested(df: pd.DataFrame, column: str, key: str) -> pd.Series:
        """Numeric value of a nested field such as inventory.lng.

            Args:
                df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
                column (str): Value used to control or describe column for this operation.
                key (str): Value used to control or describe key for this operation.

            Returns:
                pd.Series: Series containing the values described above.
        """
        if column not in df:
            return pd.Series(np.nan, index=df.index)
        return pd.to_numeric(df[column].map(lambda v: v.get(key) if isinstance(v, dict) else np.nan), errors="coerce")

    @cached
    def get_gas_storage(self, region: str = "EU", years: Optional[int] = None) -> pd.DataFrame:
        """Daily storage for one region, indexed by gas day.

            Columns: Fill %, Gas TWh, Injection GWh/d, Withdrawal GWh/d, WGV TWh, Inj cap GWh/d, Wd cap GWh/d.

            Args:
                region (str, optional): Value used to control or describe region for this operation. Defaults to 'EU'.
                years (Optional[int], optional): Value used to control or describe years for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """One row per region: fill level, 1-week change, TWh, difference to the same week's prior-years average, net flow.

            Args:
                regions (Optional[Sequence[str]], optional): Geographic regions to include in the request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Seasonal band (prior-years Avg / Min / Max by ISO week vs the current year) of the fill level.

            Args:
                region (str, optional): Value used to control or describe region for this operation. Defaults to 'EU'.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        return seasonal_band(self.get_gas_storage(region)["Fill %"], self.GAS_STORAGE_BAND_YEARS)

    def get_gas_storage_flows(self, region: str = "EU", days: int = 60) -> pd.DataFrame:
        """Injection / withdrawal and their technical capacities for the last `days` gas days, plus utilisation in %.

            Columns: Injection, Withdrawal, Net, Inj utilisation %, Wd utilisation %, 7d net (GWh/d).

            Args:
                region (str, optional): Value used to control or describe region for this operation. Defaults to 'EU'.
                days (int, optional): Number of trailing calendar days to include in the requested history. Defaults to 60.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

            Args:
                region (str, optional): Value used to control or describe region for this operation. Defaults to 'EU'.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

            Args:
                region (str, optional): Value used to control or describe region for this operation. Defaults to 'EU'.
                days (Optional[int], optional): Number of trailing calendar days to include in the requested history. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """One row per region: latest send-out, 7d / 30d averages, send-out utilisation and tank fill.

            Args:
                regions (Optional[Sequence[str]], optional): Geographic regions to include in the request. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
class TankerkoenigLoader(BaseLoader):
    """Germany-wide gasoline and diesel price statistics from Tankerkönig."""

    API_KEY_ENV = "TANKERKOENIG_API_KEY"
    STATS_URL = "https://creativecommons.tankerkoenig.de/api/v4/stats"

    @cached
    def get_fuel_price_stats(self) -> pd.DataFrame:
        """Current German mean and median pump prices for Super E5, Super E10 and diesel.

        Returns:
            pd.DataFrame: Fuel, mean and median price in EUR/litre, reporting station count, and timestamp.
        """
        response = self.http_get(self.STATS_URL, params={"apikey": self._api_key()}).json()
        if response.get("ok") is False:
            raise RuntimeError(f"Tankerkoenig returned an error: {response.get('message', 'unknown error')}")
        timestamp = response.get("timestamp")
        rows = []
        for key, label in (("E5", "Super E5"), ("E10", "Super E10"), ("Diesel", "Diesel")):
            stats = response.get(key) or {}
            if stats.get("mean") is None or stats.get("median") is None:
                continue
            minimum = stats.get("min", stats.get("minimum"))
            maximum = stats.get("max", stats.get("maximum"))
            rows.append({
                "Fuel": label,
                "Mean EUR/l": float(stats["mean"]),
                "Median EUR/l": float(stats["median"]),
                "Min EUR/l": float(minimum) if minimum is not None else np.nan,
                "Max EUR/l": float(maximum) if maximum is not None else np.nan,
                "Stations": stats.get("count"),
                "Updated": timestamp,
            })
        if not rows:
            raise RuntimeError("Tankerkoenig returned no fuel statistics")
        return pd.DataFrame(rows)

class InfraNodeFuelLoader(BaseLoader):
    """City-level fuel-price snapshot through the keyless InfraNode endpoint."""

    INFRANODE_FUEL_CITY = "kiel"
    INFRANODE_FUEL_URL = "https://infranode.dev/api/v1/cities/{city}/fuel-prices"

    @cached
    def get_fuel_price_stats(self, city: Optional[str] = None) -> pd.DataFrame:
        """Mean and median E5, E10 and diesel prices at open stations in one German city.

            InfraNode aggregates the Tankerkönig/MTS-K feed and returns station-level prices.
            The statistics are calculated from the open stations in the response.

            Args:
                city (Optional[str], optional): InfraNode city slug. Defaults to configured FUEL_CITY.

            Returns:
                pd.DataFrame: Fuel, mean and median price in EUR/litre, station count, retrieval time and city.
            """
        city = city or self.INFRANODE_FUEL_CITY
        response = self.http_get(self.INFRANODE_FUEL_URL.format(city=city)).json()
        data_block = response.get("data") if isinstance(response.get("data"), dict) else response
        payload = data_block.get("payload") if isinstance(data_block.get("payload"), dict) else data_block
        meta = response.get("meta") if isinstance(response.get("meta"), dict) else {}
        status = str(data_block.get("source_status") or meta.get("source_status") or "ok").lower()
        if status not in {"ok", "available", "fresh", "stale", "success"}:
            detail = data_block.get("message") or meta.get("message") or status
            raise RuntimeError(f"InfraNode fuel-price source status is {status}: {detail}")
        stations = payload.get("stations") or response.get("stations") or []
        opened = [
            station for station in stations
            if station.get("is_open") is True or str(station.get("is_open", "")).lower() in {"true", "1", "yes"}
        ]
        labels = {"e5": "Super E5", "e10": "Super E10", "diesel": "Diesel"}
        retrieved = data_block.get("retrieved_at") or payload.get("retrieved_at") or meta.get("retrieved_at")
        city_name = data_block.get("city_slug") or payload.get("city_slug") or city
        rows = []
        for field, label in labels.items():
            values = pd.to_numeric(pd.Series([s.get(field) for s in opened]), errors="coerce").dropna()
            if values.empty:
                continue
            rows.append({
                "Fuel": label, "Mean EUR/l": float(values.mean()), "Median EUR/l": float(values.median()),
                "Min EUR/l": float(values.min()), "Max EUR/l": float(values.max()),
                "Stations": int(len(values)), "Updated": retrieved, "City": city_name,
            })
        if not rows:
            raise RuntimeError(f"InfraNode returned no open-station fuel prices for {city_name} (source status: {status})")
        return pd.DataFrame(rows)


class EuropeanCommissionFuelHistoryLoader(BaseLoader):
    """Historical weekly German retail fuel prices from the European Commission."""

    HISTORY_URL = (
        "https://energy.ec.europa.eu/document/download/906e60ca-8b6a-44e7-8589-652854d2fd3f_en"
        "?filename=Weekly_Oil_Bulletin_Prices_History_maticni_4web.xlsx"
    )

    @cached
    def get_fuel_price_history(self, country: str = "Germany") -> pd.DataFrame:
        """Load weekly historical taxed prices for the available petroleum products.

        The Commission workbook is refreshed weekly and covers historical prices from 2005 onward.
        Eurosuper 95 is the closest comparable petrol series to German E5; the workbook has no
        separate E10 series. Prices are normalized to EUR/litre or EUR/tonne according to source units.

        Args:
            country (str, optional): Country name or code to select. Defaults to Germany.

        Returns:
            pd.DataFrame: Weekly date, fuel name, value, unit, compatible EUR/l field, and geography.
        """
        response = self.http_get(self.HISTORY_URL, timeout=45)
        workbook = pd.ExcelFile(BytesIO(response.content))
        selected = []
        for sheet in workbook.sheet_names:
            # The history workbook includes multiple subject sheets; only taxed price data
            # are suitable for comparison with pump prices.
            if "price" not in sheet.lower() or "tax" not in sheet.lower():
                continue
            raw = pd.read_excel(workbook, sheet_name=sheet, header=None)
            if raw.empty:
                continue
            frame = self._extract_country_price_table(raw, country)
            if frame is not None:
                frame["Geography"] = country
                selected.append(frame)
        if not selected:
            # The workbook's first price sheet always carries EU-wide aggregate
            # Eurosuper 95 and diesel history (columns C and D, after a multi-row header).
            # This keeps the historical chart available while clearly identifying its scope.
            first_price_sheet = next(
                (name for name in workbook.sheet_names if "price" in name.lower() and "tax" in name.lower()),
                workbook.sheet_names[0],
            )
            raw = pd.read_excel(workbook, sheet_name=first_price_sheet, header=None)
            aggregate = []
            for _, row in raw.iloc[3:].iterrows():
                if len(row) < 4:
                    continue
                date_value = pd.to_numeric(pd.Series([row.iloc[0]]), errors="coerce").iloc[0]
                petrol_value = pd.to_numeric(pd.Series([row.iloc[2]]), errors="coerce").iloc[0]
                diesel_value = pd.to_numeric(pd.Series([row.iloc[3]]), errors="coerce").iloc[0]
                if pd.isna(date_value) or date_value <= 10000:
                    continue
                aggregate.extend([
                    {"Date": date_value, "Fuel": "Eurosuper 95 (E5 proxy)", "Value": petrol_value, "Unit": "1000 l", "Geography": "EU average"},
                    {"Date": date_value, "Fuel": "Diesel", "Value": diesel_value, "Unit": "1000 l", "Geography": "EU average"},
                ])
            if not aggregate:
                raise RuntimeError(f"European Commission workbook contains no price history for {country} or EU aggregate")
            selected = [pd.DataFrame(aggregate)]
        result = pd.concat(selected, ignore_index=True).drop_duplicates(["Date", "Fuel", "Geography"])
        raw_dates = pd.to_numeric(result["Date"], errors="coerce")
        if pd.api.types.is_numeric_dtype(result["Date"]) and raw_dates.notna().any() and raw_dates.median() > 10000:
            result["Date"] = pd.Timestamp("1899-12-30") + pd.to_timedelta(raw_dates, unit="D")
        else:
            result["Date"] = pd.to_datetime(result["Date"], errors="coerce")
        result["Value"] = pd.to_numeric(result["Value"], errors="coerce")
        result = result.dropna(subset=["Date", "Value"])
        # Commission workbook reports liquid products in EUR/1,000 litres and fuel oils in EUR/tonne.
        per_litre = result["Unit"].astype(str).str.contains("1000 l|1000l", case=False, regex=True)
        result.loc[per_litre, "Value"] /= 1000
        result.loc[per_litre, "Unit"] = "EUR/l"
        result.loc[~per_litre, "Unit"] = "EUR/t"
        result["EUR/l"] = result["Value"].where(result["Unit"].eq("EUR/l"))
        result = result.sort_values(["Date", "Fuel"])
        if result.empty:
            raise RuntimeError(f"European Commission fuel-price history is empty for {country}")
        return result.reset_index(drop=True)

    @staticmethod
    def _extract_country_price_table(raw: pd.DataFrame, country: str) -> Optional[pd.DataFrame]:
        """Extract common wide or tidy layouts used in Commission workbook sheets."""
        # Tidy exports: date, country, product and value appear as named columns.
        for header_row in range(min(12, len(raw))):
            labels = [str(value).strip().lower() for value in raw.iloc[header_row].tolist()]
            date_col = next((i for i, label in enumerate(labels) if "date" in label or "week" in label), None)
            country_col = next((i for i, label in enumerate(labels) if "country" in label or "geo" in label), None)
            product_col = next((i for i, label in enumerate(labels) if "product" in label or "fuel" in label), None)
            value_col = next((i for i, label in enumerate(labels) if "price" in label or "value" in label), None)
            if None in (date_col, country_col, product_col, value_col):
                continue
            body = raw.iloc[header_row + 1:].copy()
            body.columns = labels
            country_values = body.iloc[:, country_col].astype(str).str.strip().str.casefold()
            body = body.loc[country_values.eq(country.casefold())]
            product_values = body.iloc[:, product_col].astype(str).str.casefold()
            rows = []
            for idx, row in body.iterrows():
                product = product_values.loc[idx]
                fuel = EuropeanCommissionFuelHistoryLoader._fuel_label(product)
                if fuel is None:
                    continue
                unit_col = next((i for i, label in enumerate(labels) if "unit" in label), None)
                unit = row.iloc[unit_col] if unit_col is not None else "1000 l"
                rows.append({"Date": row.iloc[date_col], "Fuel": fuel, "Value": row.iloc[value_col], "Unit": unit})
            if rows:
                return pd.DataFrame(rows)

        # Multi-level wide layout: country and product labels are spread over the
        # first few header rows, while weekly dates begin in column A.
        header_rows = next(
            (idx + 1 for idx in range(min(10, len(raw))) if str(raw.iloc[idx, 0]).strip().casefold() == "date"),
            min(3, len(raw)),
        )
        headers = raw.iloc[:header_rows].copy().ffill(axis=1)
        rows = []
        country_key = country.casefold()
        country_code = {"germany": "de", "deutschland": "de"}.get(country_key, country_key[:2])
        country_aliases = {country_key, "deutschland" if country_key == "germany" else country_key}
        for col in range(1, raw.shape[1]):
            labels = " ".join(str(v).strip().casefold() for v in headers.iloc[:, col] if pd.notna(v))
            code_match = any(token.startswith(f"{country_code}_") for token in labels.replace(" ", "\n").splitlines())
            named_match = any(alias in labels for alias in country_aliases)
            if not (code_match or named_match):
                continue
            fuel = EuropeanCommissionFuelHistoryLoader._fuel_label(labels)
            if fuel is None:
                continue
            unit = str(raw.iloc[header_rows - 1, col]) if header_rows > 1 and col < raw.shape[1] else "1000 l"
            for _, row in raw.iloc[header_rows:].iterrows():
                rows.append({"Date": row.iloc[0], "Fuel": fuel, "Value": row.iloc[col], "Unit": unit})
        if rows:
            return pd.DataFrame(rows)
        return None

    @staticmethod
    def _fuel_label(text: str) -> Optional[str]:
        """Map Commission column/product labels to concise names for the chart."""
        label = str(text).casefold()
        if "euro95" in label or "eurosuper" in label or "euro-super" in label:
            return "Eurosuper 95 (E5 proxy)"
        if "diesel" in label or "automotive gas oil" in label:
            return "Automotive diesel"
        if "heating_oil" in label or "heating oil" in label or "heizöl (ii)" in label:
            return "Heating oil"
        if "motor_lpg" in label or "motor lpg" in label or "lpg" in label:
            return "Motor LPG"
        return None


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
        """Drop the XML namespace from a tag name.

            Args:
                tag (str): Value used to control or describe tag for this operation.

            Returns:
                str: Text result described above.
        """
        return tag.rsplit("}", 1)[-1]

    def _roots(self, **params: Any) -> List[ET.Element]:
        """GET one ENTSO-E request; returns the XML roots (several when the answer is a zip archive).

            Raises RuntimeError with the platform's own reason on 'Acknowledgement' answers, e.g. 'No matching data found'.

            Args:
                None: No caller-supplied arguments.

            Returns:
                List[ET.Element]: List of output flowables or records described above.
        """
        params["securityToken"] = self._api_key()
        resp = None
        for attempt in range(4):
            resp = requests.get(
                self.ENTSOE_URL,
                params=params,
                headers={"User-Agent": self.HTTP_HEADERS["User-Agent"]},
                timeout=self.HTTP_TIMEOUT * 3,
            )
            # 429/503 and the gateway's 599 (JSON body) are transient; retry them.
            if resp.status_code in (429, 503, 599) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            break
        if resp is None:
            raise RuntimeError("ENTSO-E request failed without a response")
        if resp.status_code == 401:
            raise RuntimeError("ENTSO-E rejected the token (HTTP 401): check ENTSOE_API_KEY and 'Restful API access'")
        if resp.status_code >= 400:
            snippet = resp.content[:200].decode("utf-8", "replace").strip()
            raise RuntimeError(f"ENTSO-E HTTP {resp.status_code}: {snippet or 'no body'}")
        blobs = [resp.content]
        if resp.content[:2] == b"PK":
            import zipfile

            with zipfile.ZipFile(BytesIO(resp.content)) as zf:
                blobs = [zf.read(n) for n in zf.namelist()]
        try:
            roots = [ET.fromstring(b) for b in blobs]
        except ET.ParseError as exc:
            snippet = resp.content[:200].decode("utf-8", "replace").strip()
            raise RuntimeError(f"ENTSO-E returned non-XML (HTTP {resp.status_code}): {snippet or exc}") from exc
        first = roots[0]
        if self._strip_ns(first.tag) == "Acknowledgement_MarketDocument":
            reason = next((el.text for el in first.iter() if self._strip_ns(el.tag) == "text"), "unknown reason")
            raise RuntimeError(f"ENTSO-E: {reason}")
        return roots

    def _query(self, **params: Any) -> ET.Element:
        """GET one ENTSO-E document and return its XML root.

            Args:
                None: No caller-supplied arguments.

            Returns:
                ET.Element: ET.Element: Result described above.
        """
        return self._roots(**params)[0]

    def _parse_series(self, root: ET.Element, label_tag: str = "") -> pd.DataFrame:
        """Flatten every TimeSeries / Period / Point of a document into a tidy frame: Time (local), Value, Label.

            Missing positions inside a period (curve type A03) are forward-filled; sub-hourly data are returned as is.
            With `label_tag` (for example 'psrType') the text of that element becomes the Label; series that are
            consumption (they carry outBiddingZone_Domain.mRID, e.g. pumped storage pumping) get the suffix ' (cons)'.

            Args:
                root (ET.Element): Value used to control or describe root for this operation.
                label_tag (str, optional): Value used to control or describe label tag for this operation. Defaults to ''.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """periodStart / periodEnd parameters (UTC, yyyymmddHHMM) covering local midnight to local midnight.

            Args:
                days_back (int): Number of trailing calendar days to include before the current date.
                days_ahead (int): Number of calendar days beyond the current date to include.

            Returns:
                Dict[str, str]: Dict[str, str]: Result described above.
        """
        today = pd.Timestamp.now(tz=self.TIMEZONE).normalize()
        fmt = "%Y%m%d%H%M"
        return {
            "periodStart": (today - pd.Timedelta(days=days_back)).tz_convert("UTC").strftime(fmt),
            "periodEnd": (today + pd.Timedelta(days=days_ahead + 1)).tz_convert("UTC").strftime(fmt),
        }

    def _eic(self, zone: Optional[str]) -> str:
        """EIC code of a zone label (home zone when None).

            Args:
                zone (Optional[str]): Bidding-zone identifier used for the request.

            Returns:
                str: Text result described above.
        """
        return self.ENTSOE_ZONES[zone or self.ENTSOE_HOME_ZONE]

    # -- prices ---------------------------------------------------------------------------------------------
    def get_day_ahead_prices(self, zone: Optional[str] = None, days_back: int = 3, days_ahead: int = 1) -> pd.DataFrame:
        """Day-ahead price of one bidding zone: columns Time, Price (EUR/MWh), in the market's native resolution.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 3.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 1.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Hourly day-ahead prices of several zones side by side (index Time, one column per zone).

            Args:
                zones (Optional[Sequence[str]], optional): Bidding zones to include in the comparison. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 3.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 1.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Imbalance settlement prices (A85) of a control area: columns Time, Imbalance (EUR/MWh, mean of categories).

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 2.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Day-ahead total load forecast (MW) and, where published, actual load: columns Time, Forecast MW, Actual MW.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 1.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 2.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Day-ahead wind and solar generation forecast (MW): columns Time, Solar, Wind offshore, Wind onshore, Wind.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 1.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 2.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 7.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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
        """Day-ahead forecast vs actual for wind and solar (MW, hourly): columns Wind fc, Wind act, Solar fc, Solar act.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 7.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Physical cross-border flows (A11, MW, hourly): net import (+) / export (-) of `zone` per neighbour.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                neighbors (Optional[Sequence[str]], optional): Value used to control or describe neighbors for this operation. Defaults to None.
                days_back (int, optional): Number of trailing calendar days to include before the current date. Defaults to 3.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Production and generation unit unavailability (A77 and A80) over the configured forward window.

            Columns: Unit, Type, Nominal MW, Unavailable MW, Start, End, Planned (True for planned maintenance).
            Cancelled documents are dropped; the largest outages come first.

            Args:
                zone (Optional[str], optional): Bidding-zone identifier used for the request. Defaults to None.
                min_mw (Optional[float], optional): Minimum unavailable generation capacity to include, in megawatts. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        min_mw = self.ENTSOE_OUTAGE_MIN_MW if min_mw is None else min_mw
        roots: List[ET.Element] = []
        for document_type in ("A77", "A80"):
            offset = 0
            while True:
                try:
                    page = self._roots(
                        documentType=document_type,
                        biddingZone_Domain=self._eic(zone),
                        offset=offset,
                        **self._window(0, self.ENTSOE_OUTAGE_DAYS_AHEAD),
                    )
                except RuntimeError as exc:
                    if "No matching data" in str(exc):
                        break
                    raise
                roots.extend(page)
                # ENTSO-E outage responses are paged in batches of 200 documents.
                if len(page) < 200:
                    break
                offset += 200
        rows: List[dict] = []
        for root in roots:
            status = next((c.text for el in root.iter() if self._strip_ns(el.tag) == "docStatus" for c in el), "")
            if status in ("A09", "A13"):  # cancelled / withdrawn
                continue
            for ts in (el for el in root.iter() if self._strip_ns(el.tag) == "TimeSeries"):
                flat: Dict[str, str] = {}
                for el in ts.iter():  # retain qualified leaf names; resource records contain nested fields
                    key = self._strip_ns(el.tag)
                    value = (el.text or "").strip()
                    if value:
                        flat.setdefault(key, value)
                # The 15.1 schema has appeared both with nested master-data fields and
                # with flattened dotted IEC element names, depending on document version.
                nominal_text = next(
                    (flat[k] for k in (
                        "nominalP",
                        "Production_RegisteredResource.pSRType.powerSystemResources.nominalP",
                        "production_RegisteredResource.pSRType.powerSystemResources.nominalP",
                    ) if flat.get(k)),
                    "nan",
                )
                nominal = float(nominal_text)
                avail = float(flat.get("quantity") or 0.0)
                unit = next(
                    (flat[k] for k in (
                        "Production_RegisteredResource.name",
                        "production_RegisteredResource.name",
                        "name",
                        "production_RegisteredResource.mRID",
                    ) if flat.get(k)),
                    "",
                )
                psr_type = next(
                    (flat[k] for k in ("psrType", "production_RegisteredResource.pSRType.psrType") if flat.get(k)),
                    "",
                )

                def outage_time(date_key: str, time_key: str, fallback: str) -> Any:
                    """Combine the date and time fields used by TR 15.1 records."""
                    if flat.get(date_key) and flat.get(time_key):
                        stamp = pd.Timestamp(f"{flat[date_key]}T{flat[time_key]}")
                    elif flat.get(fallback):
                        stamp = pd.Timestamp(flat[fallback])
                    else:
                        return pd.NaT
                    if stamp.tzinfo is None:
                        stamp = stamp.tz_localize("UTC")
                    return stamp.tz_convert(self.TIMEZONE).tz_localize(None)

                rows.append(
                    {
                        "Unit": unit,
                        "Type": self.ENTSOE_PSR_NAMES.get(psr_type, psr_type or "Unknown"),
                        "Nominal MW": nominal,
                        "Unavailable MW": nominal - avail,
                        "Start": outage_time("start_DateAndOrTime.date", "start_DateAndOrTime.time", "start"),
                        "End": outage_time("end_DateAndOrTime.date", "end_DateAndOrTime.time", "end"),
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
    EQ_EEX_OHLC_CURVES = {
        "EEX DE Base": "DE Futures Power Base EUR/MWh EEX OHLC",
        "EEX DE Peak": "DE Futures Power Peak EUR/MWh EEX OHLC",
    }
    EQ_SPOT_SEARCH = "DE Price Spot EUR/MWh EPEX"
    EQ_SPOT_HISTORY_DAYS = 90
    EQ_SPOT_FREQUENCY = "PT1H"
    EQ_FORECAST_TAG = "ec"  # model used for day-ahead accuracy; falls back to the curve's first tag
    EQ_HISTORY_DAYS = 14
    EQ_FORECAST_DAYS = 7
    EQ_FREQUENCY = "PT1H"

    @property
    def client(self) -> Any:
        """The authenticated EnergyQuantified client (created on first use).

            Args:
                None: No caller-supplied arguments.

            Returns:
                Any: Any: Result described above.
        """
        if "client" not in self._cache:
            try:
                from energyquantified import EnergyQuantified
            except ImportError as exc:
                raise RuntimeError("pip install energyquantified") from exc
            self._cache["client"] = EnergyQuantified(api_key=self._api_key())
        return self._cache["client"]

    def _frequency(self, name: Optional[str] = None) -> Any:
        """Resolve a frequency name such as 'PT1H' / 'P1D' to the library enum.

            Args:
                name (Optional[str], optional): Display name or identifier of the object being processed. Defaults to None.

            Returns:
                Any: Any: Result described above.
        """
        from energyquantified.time import Frequency

        return getattr(Frequency, name or self.EQ_FREQUENCY)

    def search_curves(self, query: str, limit: int = 20, only_subscribed: Optional[bool] = None) -> pd.DataFrame:
        """Find curves by free text: columns Name, Type, Area, Frequency, Unit, Subscription.

            Args:
                query (str): Search phrase used to discover matching data or records.
                limit (int, optional): Maximum number of matching records to return. Defaults to 20.
                only_subscribed (Optional[bool], optional): Value used to control or describe only subscribed for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Exact curve name for a configured name / search phrase (cached); raises RuntimeError when nothing matches.

            Args:
                name_or_query (str): Value used to control or describe name or query for this operation.
                curve_type (Optional[str], optional): Value used to control or describe curve type for this operation. Defaults to None.

            Returns:
                str: Text result described above.
        """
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
        """Convert an EQ Timeseries into a frame with Time (tz-naive local) and one value column named `label`.

            Args:
                ts (Any): Value used to control or describe ts for this operation.
                label (str): Display label assigned to the returned series or section.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Actuals curve (curve_type TIMESERIES) for the last `days_back` days; columns Time, <label>.

            Args:
                curve (str): Vendor curve name or configured identifier to query.
                label (Optional[str], optional): Display label assigned to the returned series or section. Defaults to None.
                days_back (Optional[int], optional): Number of trailing calendar days to include before the current date. Defaults to None.
                days_ahead (int, optional): Number of calendar days beyond the current date to include. Defaults to 0.
                frequency (Optional[str], optional): Time-series sampling frequency requested from the provider. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Several actuals curves side by side (columns Time + one per label, MWh/h); skips unavailable curves.

            Args:
                curves (Optional[Dict[str, str]], optional): Mapping from display labels to vendor curve names or search phrases. Defaults to None.
                days_back (Optional[int], optional): Number of trailing calendar days to include before the current date. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        return self._merge(curves or self.EQ_ACTUAL_CURVES, lambda c, l: self.get_timeseries(c, l, days_back))

    def get_forecast(self, curve: str, label: Optional[str] = None, frequency: Optional[str] = None) -> pd.DataFrame:
        """Latest forecast instance of an INSTANCE curve; columns Time, <label>.

            Args:
                curve (str): Vendor curve name or configured identifier to query.
                label (Optional[str], optional): Display label assigned to the returned series or section. Defaults to None.
                frequency (Optional[str], optional): Time-series sampling frequency requested from the provider. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        ts = self.client.instances.latest(self.resolve_curve(curve, "INSTANCE"), frequency=self._frequency(frequency))
        return self._to_frame(ts, label or curve).reset_index()

    def _merge(self, curves: Dict[str, str], fetch: Callable[[str, str], pd.DataFrame]) -> pd.DataFrame:
        """Fetch several curves, merge on Time and skip the ones the key cannot read.

            Args:
                curves (Dict[str, str]): Mapping from display labels to vendor curve names or search phrases.
                fetch (Callable[[str, str], pd.DataFrame]): Value used to control or describe fetch for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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
        """Several forecast curves side by side (columns Time + one per label, MWh/h); skips unavailable curves.

            Args:
                curves (Optional[Dict[str, str]], optional): Mapping from display labels to vendor curve names or search phrases. Defaults to None.
                frequency (Optional[str], optional): Time-series sampling frequency requested from the provider. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        return self._merge(curves or self.EQ_FORECAST_CURVES, lambda c, l: self.get_forecast(c, l, frequency))

    def get_day_ahead_forecast(self, curve: str, label: str, days_back: Optional[int] = None) -> pd.DataFrame:
        """What the model said the day before: day-ahead 'relative' forecast issued before 12:00 (columns Time, <label>).

            Args:
                curve (str): Vendor curve name or configured identifier to query.
                label (str): Display label assigned to the returned series or section.
                days_back (Optional[int], optional): Number of trailing calendar days to include before the current date. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                days_back (Optional[int], optional): Number of trailing calendar days to include before the current date. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

    def _eq_latest_contracts(self, curve: str) -> List[Any]:
        """Latest EQ OHLC objects for one curve.

            Args:
                curve (str): Vendor curve name or configured identifier.

            Returns:
                List[Any]: OHLC objects with product/settlement/volume/open_interest attributes.
        """
        name = self.resolve_curve(curve, "OHLC")
        return list(self.client.ohlc.latest(name))

    def get_settlement_liquidity(self, months: int = 12) -> pd.DataFrame:
        """Listed-month settlement, volume and open interest from EQ OHLC objects.

        Covers EQ_OHLC_CURVES plus EQ_EEX_OHLC_CURVES. EUA on this catalogue uses
        MDEC (December) contracts rather than monthly maturities; those are kept
        with their MDEC period label. Missing OI/volume stay NaN.

            Args:
                months (int, optional): Maximum listed contracts per curve. Defaults to 12.

            Returns:
                pd.DataFrame: Market, Contract, Period, Expiry, Settlement, Volume, Open Interest, Rank.
        """
        rows: List[Dict[str, Any]] = []
        curve_map = {**self.EQ_OHLC_CURVES, **self.EQ_EEX_OHLC_CURVES}
        for label, curve in curve_map.items():
            try:
                objects = self._eq_latest_contracts(curve)
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - one curve may be outside the subscription
                logger.warning("EQ liquidity curve '%s' skipped: %s", label, exc)
                continue
            monthly = []
            for obj in objects:
                product = getattr(obj, "product", None)
                period = str(getattr(product, "period", "") or "")
                if period.upper() not in {"MONTH", "MDEC"}:
                    continue
                delivery = pd.Timestamp(getattr(product, "delivery", pd.NaT))
                if pd.isna(delivery):
                    continue
                monthly.append(
                    {
                        "Market": label,
                        "Contract": delivery.strftime("%b-%y") if period.upper() == "MONTH" else f"Dec-{delivery.year} (MDEC)",
                        "Period": period,
                        "Expiry": delivery.tz_localize(None) if delivery.tzinfo else delivery,
                        "Settlement": float(obj.settlement) if getattr(obj, "settlement", None) is not None else np.nan,
                        "Volume": float(obj.volume) if getattr(obj, "volume", None) is not None else np.nan,
                        "Open Interest": float(obj.open_interest)
                        if getattr(obj, "open_interest", None) is not None
                        else np.nan,
                    }
                )
            monthly.sort(key=lambda r: r["Expiry"])
            monthly = [r for r in monthly if r["Expiry"] >= pd.Timestamp.now().normalize()]
            if label.startswith("EEX"):
                for row in monthly[:months]:
                    delivery = row["Expiry"].date()
                    for field_name, column in (("volume", "Volume"), ("open_interest", "Open Interest")):
                        try:
                            from energyquantified.data.ohlc import OHLCField

                            ts = self.client.ohlc.load_delivery_as_timeseries(
                                self.resolve_curve(curve, "OHLC"),
                                begin=(pd.Timestamp.now().normalize() - pd.Timedelta(days=7)).date(),
                                end=pd.Timestamp.now().date(),
                                period="month",
                                delivery=delivery,
                                field=getattr(OHLCField, field_name.upper(), field_name),
                                fill="fill-holes",
                            )
                            series = pd.Series([float(v.value) for v in ts.data if getattr(v, "value", None) is not None])
                            if not series.empty:
                                row[column] = float(series.iloc[-1])
                        except Exception:  # noqa: BLE001 - EEX volume/OI stay NaN where the field is unavailable
                            continue
            for rank, row in enumerate(monthly[:months], start=1):
                row["Rank"] = rank
                total_oi = sum(r["Open Interest"] for r in monthly[:months] if pd.notna(r["Open Interest"]))
                row["OI share %"] = row["Open Interest"] / total_oi * 100 if total_oi and pd.notna(row["Open Interest"]) else np.nan
                rows.append(row)
        if not rows:
            raise RuntimeError("no EQ listed-contract liquidity returned")
        return pd.DataFrame(rows)

    def get_forecast_revisions(self, days: int = 7) -> Tuple[pd.DataFrame, pd.DataFrame]:
        """Latest vs previous EQ forecast-instance revisions for DE wind, solar and load.

        Uses the deterministic 'ec' instances (latest two per curve), aligns them on
        delivery time, and aggregates the change over the next `days` days plus the
        residual-load revision implied by the three legs. Units are GW (values /1000
        from MWh/h), residual revision = load - wind - solar revisions.

            Args:
                days (int, optional): Forward horizon in days for the aggregate revision. Defaults to 7.

            Returns:
                Tuple[pd.DataFrame, pd.DataFrame]: (wide hourly latest/previous/revision frame, per-leg summary).
        """
        frames: Dict[str, pd.DataFrame] = {}
        metas: Dict[str, Dict[str, Any]] = {}
        for label, curve in self.EQ_FORECAST_CURVES.items():
            name = self.resolve_curve(curve, "INSTANCE")
            instances = self.client.instances.list(name, tags=[self.EQ_FORECAST_TAG], limit=2)
            if len(instances) < 2:
                continue
            loaded = list(self.client.instances.load(name, tags=[self.EQ_FORECAST_TAG], limit=2))
            loaded.sort(key=lambda ts: pd.Timestamp(getattr(ts.instance, "issued")), reverse=True)
            if len(loaded) < 2:
                continue
            ordered = [loaded[0].instance, loaded[1].instance]
            latest_ts, previous_ts = loaded[0], loaded[1]
            latest = self._to_frame(latest_ts, f"{label} latest").reset_index()
            previous = self._to_frame(previous_ts, f"{label} previous").reset_index()
            merged = latest.merge(previous, on="Time", how="inner")
            if merged.empty:
                continue
            frames[label] = merged.set_index("Time")
            metas[label] = {
                "latest_issued": pd.Timestamp(ordered[0].issued),
                "previous_issued": pd.Timestamp(ordered[1].issued),
                "latest_created": pd.Timestamp(ordered[0].created) if getattr(ordered[0], "created", None) else pd.NaT,
            }
        if not frames:
            raise RuntimeError("no EQ forecast revisions available")
        wide = pd.concat(frames.values(), axis=1)
        wide = wide.loc[:, ~wide.columns.duplicated()].sort_index()
        for label in frames:
            wide[f"{label} revision GW"] = (wide[f"{label} latest"] - wide[f"{label} previous"]) / 1000.0
        if {"DE wind power", "DE solar power", "DE consumption"} <= set(frames):
            wide["Residual load latest GW"] = (
                wide["DE consumption latest"] - wide["DE wind power latest"] - wide["DE solar power latest"]
            ) / 1000.0
            wide["Residual load previous GW"] = (
                wide["DE consumption previous"] - wide["DE wind power previous"] - wide["DE solar power previous"]
            ) / 1000.0
            wide["Residual load revision GW"] = (
                wide["Residual load latest GW"] - wide["Residual load previous GW"]
            )
        horizon_end = wide.index.min() + pd.Timedelta(days=days)
        window = wide[wide.index < horizon_end]
        rows: List[Dict[str, Any]] = []
        for label in frames:
            col = f"{label} revision GW"
            meta = metas[label]
            rows.append(
                {
                    "Series": label,
                    "Latest issued": meta["latest_issued"],
                    "Previous issued": meta["previous_issued"],
                    "Revision avg GW": window[col].mean() if col in window else np.nan,
                    "Revision sum GWh": window[col].sum() if col in window else np.nan,
                    "Revision max abs GW": window[col].abs().max() if col in window else np.nan,
                }
            )
        if "Residual load revision GW" in wide.columns:
            rows.append(
                {
                    "Series": "Residual load",
                    "Latest issued": metas["DE wind power"]["latest_issued"],
                    "Previous issued": metas["DE wind power"]["previous_issued"],
                    "Revision avg GW": window["Residual load revision GW"].mean(),
                    "Revision sum GWh": window["Residual load revision GW"].sum(),
                    "Revision max abs GW": window["Residual load revision GW"].abs().max(),
                }
            )
        return wide.reset_index(), pd.DataFrame(rows)

    def get_front_month(
        self, curve: Optional[str] = None, days: int = 90, period: str = "month", front: int = 1
    ) -> pd.DataFrame:
        """Settlement history of a continuous front contract of an OHLC curve; columns Time, Settlement.

            Args:
                curve (Optional[str], optional): Vendor curve name or configured identifier to query. Defaults to None.
                days (int, optional): Number of trailing calendar days to include in the requested history. Defaults to 90.
                period (str, optional): Delivery or aggregation period for the requested futures contract. Defaults to 'month'.
                front (int, optional): Nearest-contract rank, where 1 selects the front contract. Defaults to 1.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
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

            Args:
                curve (Optional[str], optional): Vendor curve name or configured identifier to query. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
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

    @cached
    def get_settlement_summary(self, days: int = 120) -> pd.DataFrame:
        """Latest EQ exchange settlements with 7/30-day changes, one row per configured OHLC curve.

            Args:
                days (int, optional): Trailing calendar days of settlement history to fetch. Defaults to 120.

            Returns:
                pd.DataFrame: Curve, Latest, As of, 7-day %, 30-day %, vs 50-day MA % (exchange settlements).
        """
        rows: List[Dict[str, Any]] = []
        for label, curve in self.EQ_OHLC_CURVES.items():
            try:
                hist = self.get_front_month(curve, days=days).set_index("Time")["Settlement"].dropna().sort_index()
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - one curve may be outside the subscription
                logger.warning("EQ settlement summary: curve '%s' skipped: %s", label, exc)
                continue
            if hist.empty:
                continue
            latest_date = hist.index[-1]
            latest = float(hist.iloc[-1])
            changes: Dict[int, float] = {}
            for horizon in (7, 30):
                reference = hist.loc[: latest_date - pd.Timedelta(days=horizon)]
                changes[horizon] = pct_change(latest, float(reference.iloc[-1])) if not reference.empty else np.nan
            ma50 = hist.tail(50).mean()
            rows.append(
                {
                    "Curve": label,
                    "Latest": latest,
                    "As of": latest_date,
                    "7-day %": changes[7],
                    "30-day %": changes[30],
                    "vs 50d MA %": pct_change(latest, float(ma50)) if pd.notna(ma50) else np.nan,
                }
            )
        if not rows:
            raise RuntimeError("no EQ settlement curves available for this key")
        return pd.DataFrame(rows)

    def get_epex_spot_history(self, days_back: Optional[int] = None) -> pd.DataFrame:
        """Load subscribed German EPEX day-ahead spot prices from the best matching EQ time-series curve.

            Args:
                days_back (Optional[int]): Calendar days to retrieve. Defaults to EQ_SPOT_HISTORY_DAYS.

            Returns:
                pd.DataFrame: Hourly prices with columns Time and EPEX Spot, in the curve's quoted unit.
        """
        days = self.EQ_SPOT_HISTORY_DAYS if days_back is None else days_back
        cache_key = ("epex_spot_curve", self.EQ_SPOT_SEARCH)
        curve = self._cache.get(cache_key)
        if curve is None:
            candidates = []
            for subscription in (True, None):
                try:
                    candidates = self.client.metadata.curves(
                        q=self.EQ_SPOT_SEARCH,
                        curve_type="TIMESERIES",
                        only_subscribed=subscription,
                        page_size=50,
                    )
                except Exception as exc:  # noqa: BLE001 - attempt alternate catalogue search
                    logger.info("EQ EPEX curve search failed: %s", exc)
                    continue
                if candidates:
                    break
            names = [c.name for c in candidates]
            matches = [name for name in names if "epex" in name.lower() and "de" in name.lower() and "spot" in name.lower()]
            if not matches:
                raise RuntimeError("no German EPEX spot time-series curve found in the EQ catalogue")
            curve = matches[0]
            self._cache[cache_key] = curve
        today = pd.Timestamp.now().normalize()
        ts = self.client.timeseries.load(
            curve,
            begin=(today - pd.Timedelta(days=days)).date(),
            end=(today + pd.Timedelta(days=1)).date(),
            frequency=self._frequency(self.EQ_SPOT_FREQUENCY),
        )
        return self._to_frame(ts, "EPEX Spot").reset_index()


class RebaseEnergyLoader(BaseLoader):
    """Fetch European power-system time series from the Rebase Grid API.

    Args:
        None: Configure this loader through ``from_config`` or its uppercase settings.
    """

    API_KEY_ENV = "RebaseEnergyAPI"
    REBASE_BASE_URL = "https://grid.rebase.energy/api/v1"
    REBASE_ENTITY = "DE-LU"
    REBASE_PROVIDER = "entsoe"
    REBASE_HISTORY_DAYS = 3
    REBASE_SERIES = {
        "Day-ahead price": "price.day_ahead.day_ahead_auction_price",
        "Load": "consumption.realised_load.total_load",
        "Wind onshore": "production.realised_output.actual_generation_per_type.wind_onshore",
        "Solar": "production.realised_output.actual_generation_per_type.solar",
    }

    def get_series(self, slug: str, label: str, days_back: Optional[int] = None) -> pd.DataFrame:
        """Retrieve one Rebase time series, retrying without a rejected key for open-access data.

            Args:
                slug (str): Rebase time-series identifier, such as the day-ahead price slug.
                label (str): Display name assigned to the numeric values in the returned frame.
                days_back (Optional[int]): Number of trailing calendar days to request. Defaults to REBASE_HISTORY_DAYS.

            Returns:
                pd.DataFrame: Sorted observations with columns Time and ``label``.
        """
        days = self.REBASE_HISTORY_DAYS if days_back is None else days_back
        end = pd.Timestamp.now(tz="UTC").floor("h")
        start = end - pd.Timedelta(days=days)
        url = f"{self.REBASE_BASE_URL}/entities/{self.REBASE_ENTITY}/timeseries/{slug}/values"
        params = {"provider": self.REBASE_PROVIDER, "start": start.isoformat(), "end": end.isoformat()}
        api_key = self.API_KEY or os.environ.get(self.API_KEY_ENV, "")
        headers = dict(self.HTTP_HEADERS)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response = requests.get(url, params=params, headers=headers, timeout=self.HTTP_TIMEOUT)
        if response.status_code == 401 and api_key:
            logger.warning("Rebase rejected the configured API key; retrying '%s' without a key under open access", slug)
            response = requests.get(url, params=params, headers=self.HTTP_HEADERS, timeout=self.HTTP_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        records = payload
        if isinstance(payload, dict):
            for key in ("points", "values", "data", "results", "items"):
                if isinstance(payload.get(key), list):
                    records = payload[key]
                    break
        if not isinstance(records, list):
            raise RuntimeError(f"Rebase returned an unsupported payload for {slug}")
        rows = []
        for item in records:
            if isinstance(item, dict):
                stamp = next(
                    (item[k] for k in ("valid_time", "timestamp", "time", "datetime", "date", "start") if k in item), None
                )
                value = next((item[k] for k in ("value", "v", "amount") if k in item), None)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                stamp, value = item[0], item[1]
            else:
                continue
            if stamp is not None and value is not None:
                try:
                    rows.append({"Time": pd.Timestamp(stamp), label: float(value)})
                except (TypeError, ValueError):
                    continue
        if not rows:
            raise RuntimeError(f"Rebase returned no parseable observations for {slug}")
        result = pd.DataFrame(rows).drop_duplicates("Time").sort_values("Time").reset_index(drop=True)
        if result["Time"].dt.tz is not None:
            result["Time"] = result["Time"].dt.tz_convert(self.TIMEZONE).dt.tz_localize(None)
        return result

    def get_german_power(self, days_back: Optional[int] = None) -> pd.DataFrame:
        """Merge configured German power prices, load, wind and solar actuals by observation time.

            Args:
                days_back (Optional[int]): Number of trailing calendar days to request for each series.
                    Defaults to REBASE_HISTORY_DAYS.

            Returns:
                pd.DataFrame: Outer-joined Rebase observations with a Time column and available series columns.
        """
        frames = []
        for label, slug in self.REBASE_SERIES.items():
            try:
                frames.append(self.get_series(slug, label, days_back))
            except MissingApiKey:
                raise
            except Exception as exc:  # noqa: BLE001 - individual series may be unlicensed or temporarily unavailable
                logger.warning("Rebase series '%s' skipped: %s", label, exc)
        if not frames:
            raise RuntimeError("no configured Rebase Grid series were available")
        merged = frames[0]
        for frame in frames[1:]:
            merged = merged.merge(frame, on="Time", how="outer")
        return merged.sort_values("Time").reset_index(drop=True)


class RamPriceLoader(BaseLoader):
    """Daily computer RAM prices: US retail DDR5 kits and DRAM spot chips in USD.

    The data comes from the free GeniusTechLab JSON feed (upstream: MemoryIndex
    spot prices and US retail listings), published under CC BY 4.0 with an
    attribution credit and no API key. The spot series mirror the DRAMeXchange
    board: DDR5/DDR4 chip session averages in USD per chip.
    """

    RAM_PRICE_HISTORY_URL = "https://geniustechlab.com/data/ram-prices-history.json"
    RAM_PRICE_DAYS = 365
    RAM_PRICE_SERIES: Dict[str, str] = {
        "RTL-16G": "Retail DDR5 16GB module",
        "RTL-32G": "Retail DDR5 32GB kit (2x16GB)",
        "RTL-64G": "Retail DDR5 64GB kit (2x32GB)",
        "DDR5-16G": "DDR5 16Gb spot chip",
        "DDR4-16G": "DDR4 16Gb spot chip",
        "DDR4-8G": "DDR4 8Gb spot chip",
    }
    @cached
    def get_ram_prices(self, days: Optional[int] = None) -> pd.DataFrame:
        """Download the daily RAM price history as a wide frame indexed by date.

            Args:
                days (Optional[int], optional): Trailing calendar days to keep. Defaults to RAM_PRICE_DAYS.

            Returns:
                pd.DataFrame: Observation-date index and one USD price column per configured series.
        """
        records = self.http_get(self.RAM_PRICE_HISTORY_URL).json()
        if not isinstance(records, list) or not records:
            raise RuntimeError("RAM price feed returned no history records")
        rows: List[Dict[str, Any]] = []
        for record in records:
            if not isinstance(record, dict):
                continue
            stamp = record.get("page_date") or record.get("fetched")
            series = record.get("series")
            if not stamp or not isinstance(series, dict):
                continue
            date = pd.to_datetime(stamp, errors="coerce")
            if pd.isna(date):
                continue
            row: Dict[str, Any] = {"Date": date}
            for key, label in self.RAM_PRICE_SERIES.items():
                item = series.get(key)
                price = item.get("price") if isinstance(item, dict) else item
                row[label] = pd.to_numeric(price, errors="coerce") if price is not None else np.nan
            rows.append(row)
        if not rows:
            raise RuntimeError("RAM price feed contains no parseable observations")
        prices = (
            pd.DataFrame(rows)
            .drop_duplicates("Date", keep="last")
            .sort_values("Date")
            .set_index("Date")
        )
        prices = prices[[col for col in prices.columns if prices[col].notna().any()]]
        if prices.empty:
            raise RuntimeError("RAM price feed contains no configured series")
        keep = int(days or self.RAM_PRICE_DAYS)
        if keep > 0:
            prices = prices.loc[prices.index >= prices.index.max() - pd.Timedelta(days=keep - 1)]
        return prices

    def get_ram_price_summary(self, prices: pd.DataFrame) -> pd.DataFrame:
        """Latest price per RAM series with 7-day and 30-day percentage changes.

            Args:
                prices (pd.DataFrame): Wide daily price frame from get_ram_prices.

            Returns:
                pd.DataFrame: Series, latest USD price, as-of date, and 7-day / 30-day changes in percent.
        """
        rows: List[Dict[str, Any]] = []
        for label in prices.columns:
            series = prices[label].dropna().sort_index()
            if series.empty:
                continue
            latest_date = series.index[-1]
            latest = float(series.iloc[-1])
            changes: Dict[int, float] = {}
            for horizon in (7, 30):
                reference = series.loc[: latest_date - pd.Timedelta(days=horizon)]
                changes[horizon] = pct_change(latest, float(reference.iloc[-1])) if not reference.empty else np.nan
            rows.append(
                {
                    "Series": label,
                    "Latest (USD)": latest,
                    "As of": latest_date,
                    "7-day %": changes[7],
                    "30-day %": changes[30],
                }
            )
        if not rows:
            raise RuntimeError("RAM price summary needs at least one series with data")
        return pd.DataFrame(rows)

    def get_ram_price_index(self, prices: pd.DataFrame) -> pd.DataFrame:
        """Rebase each RAM price series to 100 at its first available observation.

            Args:
                prices (pd.DataFrame): Wide daily price frame from get_ram_prices.

            Returns:
                pd.DataFrame: Long frame with Date, Series and Index (start = 100) columns.
        """
        indexed = prices.copy()
        for label in prices.columns:
            series = prices[label].dropna()
            if not series.empty and float(series.iloc[0]) != 0.0:
                indexed[label] = prices[label] / float(series.iloc[0]) * 100
        long = indexed.reset_index(names="Date").melt("Date", var_name="Series", value_name="Index").dropna()
        if long.empty:
            raise RuntimeError("RAM price index needs at least one series with data")
        return long
