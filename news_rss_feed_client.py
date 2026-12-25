"""One client for every news / RSS source: FinNews, plain RSS, Trading Economics, Eurex events.

Depends only on data_loading.BaseLoader (copy both files together), feedparser and pandas.
All get_* methods return DataFrames with the core columns:
    Published (datetime, tz-naive), Title, Summary, Link, Source

    client = NewsFeedClient.from_config(config)       # or NewsFeedClient(ENERGY_RSS_FEEDS={...})
    df = client.get_energy_news(since=pd.Timestamp.now() - pd.Timedelta(days=3))
"""

import calendar
from typing import Dict, List, Optional

import feedparser
import pandas as pd

from data_loading import BaseLoader, cap_per_group, logger, safe_call

NEWS_COLUMNS = ["Published", "Title", "Summary", "Link", "Source"]


def _ensure_pkg_resources() -> None:
    """FinNews imports pkg_resources, which recent setuptools versions no longer ship; provide a minimal stand-in.

        Args:
            None: No caller-supplied arguments.

        Returns:
            None: None. Performs the documented operation without returning a value.
    """
    try:
        import pkg_resources  # noqa: F401
    except ImportError:
        import importlib.util
        import os
        import sys
        import types

        def resource_filename(package: str, resource: str) -> str:
            """Path of a file inside an installed package.

                Args:
                    package (str): Value used to control or describe package for this operation.
                    resource (str): Value used to control or describe resource for this operation.

                Returns:
                    str: Text result described above.
            """
            spec = importlib.util.find_spec(package)
            base = os.path.dirname(spec.origin) if spec and spec.origin else ""
            return os.path.join(base, resource)

        stub = types.ModuleType("pkg_resources")
        stub.resource_filename = resource_filename  # type: ignore[attr-defined]
        sys.modules["pkg_resources"] = stub


class NewsFeedClient(BaseLoader):
    """Single client for every news source: plain RSS / Atom feeds, FinNews, Trading Economics, Eurex events.

    All get_* methods return DataFrames with the columns Published, Title, Summary, Link, Source (Eurex events excepted).
    """

    ENERGY_KEYWORDS = [
        "oil",
        "crude",
        "brent",
        "opec",
        "natural gas",
        "lng",
        "ttf",
        "power price",
        "electricity",
        "energy",
        "carbon",
        "emission",
        "renewable",
        "wind",
        "solar",
        "nuclear",
        "pipeline",
        "refinery",
        "gasoline",
        "diesel",
        "utility",
        "grid",
        "gas storage",
        "strom",
        "gas",
        "öl",
    ]
    ENERGY_NEWS_MAX_PER_SOURCE = 4
    ENERGY_NEWS_MAX_TOTAL = 24
    ENERGY_NEWS_TOPICS = {
        "Oil & refining": ["oil", "crude", "brent", "opec", "refinery", "refining", "gasoline", "diesel", "jet fuel"],
        "Gas & LNG": ["natural gas", "lng", "ttf", "pipeline", "gas storage", "gas", "henry hub"],
        "Power & renewables": ["power", "electricity", "wind", "solar", "renewable", "grid", "battery", "nuclear", "hydrogen", "geothermal"],
        "Carbon & climate": ["carbon", "emission", "climate", "carbon capture"],
        "Policy & security": ["sanction", "energy security", "policy", "regulation", "tariff"],
    }
    ENERGY_RSS_FEEDS = {
        "OilPrice": "https://oilprice.com/rss/main",
        "Rigzone": "https://www.rigzone.com/news/rss/rigzone_latest.aspx",
        "EIA Today in Energy": "https://www.eia.gov/rss/todayinenergy.xml",
        "EnergyIntel": "https://www.energyintel.com/rss-feed.rss",
        "CNBC Energy": "https://www.cnbc.com/id/19836768/device/rss/rss.html",
        "Utility Dive": "https://www.utilitydive.com/feeds/news/",
        "Clean Energy Wire": "https://www.cleanenergywire.org/rss.xml",
    }
    EUREX_FEED_URL = "https://www.eurex.com/ex-en/trade/trading-calendar/2800!tc-rss"
    EUREX_FILTER_MODE = "Instrument"
    EUREX_EVENT_HORIZON_DAYS = 30
    EUREX_INSTRUMENTS = [
        "Three-Month EURIBOR Futures",
        "Options on Three-Month EURIBOR Futures",
        "ETF options",
        "FX derivatives",
        "options on fixed income futures (standard expiration)",
        "Options on Three-Month EURIBOR Futures (standard)",
        "fixed income futures",
    ]
    FEED_TOPIC_DICT = {
        "CNBC": [
            "business",
            "politics",
            "capital connection",
            "mad money",
            "earnings",
            "worldwide exchange",
            "trader talk",
            "europe news",
            "options action",
            "asia news",
            "fast money",
            "closing bell",
            "top news",
            "financial advisors",
            "buffett watch",
            "investing",
            "futures now",
            "energy",
            "technology",
            "street signs",
            "us news",
            "analyst interviews",
            "world news",
            "market insider",
            "economy",
            "finance",
        ],
        "FT": ["news"],
        "WSJ": ["opinion", "technology news", "world news", "markets news", "us business"],
        "Reddit": ["$stocks", "$news", "$stockmarket", "$wallstreetbets", "$finance", "$investing"],
        "Reuters": [
            "top news",
            "energy and environmnent",
            "business",
            "politics",
            "us news",
            "world news",
            "technology",
        ],
        "MarketWatch": [
            "stocks to watch",
            "top stories",
            "mutual funds",
            "newsletters and research",
            "banking",
            "real-time headlines",
            "financial services",
            "marketpulse",
        ],
        "CNN Money": [
            "top stories",
            "most popular",
            "funds",
            "companies",
            "markets",
            "the buzz",
            "technology",
            "economy",
            "international",
        ],
        "Investing.com": [
            "stock market news",
            "economy news",
            "forex news",
            "bonds analysis and opinion",
            "commodities and futures news",
            "central bank speeches",
            "editor picks",
            "economic indicators news",
            "cryptocurrency news",
            "latest news",
            "most popular news",
            "market overview",
        ],
        "Yahoo Finance": ["most viewed stories", "top stories"],
    }
    FINNEWS_CLASSES = {
        "CNBC": "CNBC",
        "FT": "FT",
        "WSJ": "WSJ",
        "Reddit": "Reddit",
        "Reuters": "Reuters",
        "MarketWatch": "MarketWatch",
        "CNN Money": "CNNMoney",
        "Investing.com": "Investing",
        "Yahoo Finance": "Yahoo",
    }
    GENERIC_RSS_FEEDS = {
        "Handelsblatt": "https://www.handelsblatt.com/contentexport/feed/finanzen",
        "Capital": "https://www.capital.de/rss",
        "BoerseFrankfurt": "https://api.boerse-frankfurt.de/v1/feeds/news.rss",
        "MarketWatchTopS": "http://www.marketwatch.com/rss/topstories",
    }
    NEWS_MAX_PER_SOURCE = 4
    NEWS_MAX_TOTAL = 40
    RSS_COUNTRY_DICT = {
        "USA": "united-states",
        "Europe": "european-union",
        "China": "china",
        "Russia": "russia",
        "Germany": "germany",
        "United-Kingdom": "united-kingdom",
        "World": "world",
    }
    TE_NEWS_MAX_TOTAL = 15
    TRADING_ECONOMICS_COUNTRIES = ["World", "Europe", "China", "Germany", "United-Kingdom"]
    TRADING_ECONOMICS_URL = "https://tradingeconomics.com"

    def parse_feed(self, url: str, source: str, extra_fields: Optional[List[str]] = None) -> pd.DataFrame:
        """Fetch and parse RSS/Atom with configured HTTP timeout and clear source errors.

            Args:
                url (str): HTTP or feed URL to request.
                source (str): Value used to control or describe source for this operation.
                extra_fields (Optional[List[str]], optional): Value used to control or describe extra fields for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        fields = {"Published": "published", "Title": "title", "Summary": "summary", "Link": "link"}
        for name in extra_fields or []:
            fields[name.capitalize()] = name
        # feedparser's URL mode uses urllib with no project timeout/retry policy and
        # returns an empty feed on DNS/HTTP failures. Fetch with BaseLoader instead
        # so failures are logged distinctly from a feed that simply has no articles.
        response = self.http_get(url)
        parsed = feedparser.parse(response.content, response_headers=dict(response.headers))
        if parsed.bozo and not parsed.entries:
            raise RuntimeError(f"Invalid RSS/Atom from {url}: {parsed.bozo_exception}")
        if parsed.bozo:
            logger.info("RSS feed %s has a parse warning but %d entries were recovered: %s", source, len(parsed.entries), parsed.bozo_exception)
        if not parsed.entries:
            raise RuntimeError(f"RSS/Atom feed returned no entries: {url}")
        rows = []
        for entry in parsed.entries:
            row = {col: entry.get(key, "") for col, key in fields.items()}
            # Some valid feeds include timezone abbreviations (e.g. EST) that
            # pandas/dateutil cannot parse, while feedparser has already resolved
            # them into a UTC struct_time.
            if not pd.notna(pd.to_datetime(row["Published"], utc=True, errors="coerce", format="mixed")):
                published = entry.get("published_parsed") or entry.get("updated_parsed")
                if published:
                    row["Published"] = pd.Timestamp(calendar.timegm(published), unit="s", tz="UTC").isoformat()
            rows.append(row)
        result = self._finalise(pd.DataFrame(rows, columns=list(fields)), source)
        if result.empty:
            raise RuntimeError(f"RSS/Atom feed had {len(parsed.entries)} entries but no usable publication dates: {url}")
        logger.info("RSS feed %s: %d articles parsed", source, len(result))
        return result

    def _finalise(self, df: pd.DataFrame, source: str) -> pd.DataFrame:
        """Unify dtypes: tz-naive datetime in local time, Source column.

            Args:
                df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
                source (str): Value used to control or describe source for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        df = df.copy()
        df["Source"] = source
        published = pd.to_datetime(df["Published"], utc=True, errors="coerce", format="mixed")
        df["Published"] = published.dt.tz_convert(self.TIMEZONE).dt.tz_localize(None)
        return df.dropna(subset=["Published"]).reset_index(drop=True)

    @safe_call(default=lambda: pd.DataFrame(columns=NEWS_COLUMNS))
    def get_finnews_news(self, topic_dict: Optional[Dict[str, List[str]]] = None) -> pd.DataFrame:
        """News from the FinNews library (CNBC, FT, WSJ, ...) restricted to the configured topics.

            Args:
                topic_dict (Optional[Dict[str, List[str]]], optional): Value used to control or describe topic dict for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if topic_dict is None:
            topic_dict = self.FEED_TOPIC_DICT
        _ensure_pkg_resources()
        import FinNews as fn

        frames = []
        for label, class_name in self.FINNEWS_CLASSES.items():
            try:
                feed = getattr(fn, class_name)(topics=["*"])
                for topic in feed.get_current_topics():
                    if topic not in topic_dict.get(label, []):
                        feed.remove_topics([topic])
                rows = [
                    {
                        "Published": getattr(e, "published", ""),
                        "Title": getattr(e, "title", ""),
                        "Summary": getattr(e, "summary", ""),
                        "Link": getattr(e, "link", ""),
                    }
                    for e in feed.get_news()
                ]
                frames.append(self._finalise(pd.DataFrame(rows, columns=NEWS_COLUMNS[:-1]), label))
            except Exception as exc:
                logger.warning("FinNews source %s failed: %s", label, exc)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=NEWS_COLUMNS)

    def get_generic_feeds(self, feeds: Optional[Dict[str, str]] = None) -> pd.DataFrame:
        """All plain RSS feeds from config.GENERIC_RSS_FEEDS.

            Args:
                feeds (Optional[Dict[str, str]], optional): Value used to control or describe feeds for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if feeds is None:
            feeds = self.GENERIC_RSS_FEEDS
        frames = []
        for source, url in feeds.items():
            try:
                frames.append(self.parse_feed(url, source))
            except Exception as exc:
                logger.warning("RSS feed %s failed: %s", source, exc)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=NEWS_COLUMNS)

    def get_trading_economics_feeds(
        self, countries: Optional[List[str]] = None, country_dict: Optional[Dict[str, str]] = None
    ) -> pd.DataFrame:
        """Trading Economics country feeds plus the global latest-news feed.

            Args:
                countries (Optional[List[str]], optional): Value used to control or describe countries for this operation. Defaults to None.
                country_dict (Optional[Dict[str, str]], optional): Value used to control or describe country dict for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if countries is None:
            countries = self.TRADING_ECONOMICS_COUNTRIES
        if country_dict is None:
            country_dict = self.RSS_COUNTRY_DICT
        base = self.TRADING_ECONOMICS_URL
        urls = {f"TE {c}": f"{base}/{country_dict[c]}/rss" for c in countries if c in country_dict}
        urls["TE Latest"] = f"{base}/rss/news.aspx"
        frames = []
        for source, url in urls.items():
            try:
                frames.append(self.parse_feed(url, source, extra_fields=["author"]))
            except Exception as exc:
                logger.warning("Trading Economics feed %s failed: %s", source, exc)
        if not frames:
            return pd.DataFrame(columns=NEWS_COLUMNS)
        return pd.concat(frames, ignore_index=True).drop_duplicates(subset="Link")

    @safe_call(default=lambda: pd.DataFrame(columns=["Published", "Instrument"]))
    def get_eurex_events(
        self,
        week_start: pd.Timestamp,
        week_end: pd.Timestamp,
        instruments: Optional[List[str]] = None,
        mode: Optional[str] = None,
        feed_url: Optional[str] = None,
    ) -> pd.DataFrame:
        """Eurex 'Last Trading Day' events between week_start and week_end.

            mode="Instrument": only the configured instruments. mode="Week": every expiry in the window.
            week_start / week_end must be tz-aware (Europe/Berlin).

            Args:
                week_start (pd.Timestamp): Value used to control or describe week start for this operation.
                week_end (pd.Timestamp): Value used to control or describe week end for this operation.
                instruments (Optional[List[str]], optional): Value used to control or describe instruments for this operation. Defaults to None.
                mode (Optional[str], optional): Value used to control or describe mode for this operation. Defaults to None.
                feed_url (Optional[str], optional): Value used to control or describe feed url for this operation. Defaults to None.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        if instruments is None:
            instruments = self.EUREX_INSTRUMENTS
        if mode is None:
            mode = self.EUREX_FILTER_MODE
        if feed_url is None:
            feed_url = self.EUREX_FEED_URL
        response = self.http_get(feed_url)
        parsed = feedparser.parse(response.content, response_headers=dict(response.headers))
        if parsed.bozo and not parsed.entries:
            raise RuntimeError(f"Invalid Eurex RSS feed: {parsed.bozo_exception}")
        df = pd.DataFrame([{"Published": e.get("published", ""), "Title": e.get("title", "")} for e in parsed.entries])
        if df.empty:
            return pd.DataFrame(columns=["Published", "Instrument"])
        df["Published"] = pd.to_datetime(df["Published"], utc=True, errors="coerce").dt.tz_convert(self.TIMEZONE)
        df = df[df["Title"].str.contains("Last Trading Day", case=False, na=False)].copy()
        df["Instrument"] = df["Title"].str.replace(r"(?i)^Last Trading Day for ", "", regex=True)
        df = df[(df["Published"] >= week_start) & (df["Published"] <= week_end)]
        if mode == "Instrument":
            wanted = {i.lower() for i in instruments}
            df = df[df["Instrument"].str.lower().isin(wanted)]
        df["Instrument"] = df["Instrument"].str.capitalize()
        df["Published"] = df["Published"].dt.strftime("%d-%m-%Y")
        return df[["Published", "Instrument"]].reset_index(drop=True)

    def get_market_news(self, since: pd.Timestamp) -> pd.DataFrame:
        """All general news since `since`, newest first, capped per source and in total.

            Args:
                since (pd.Timestamp): Value used to control or describe since for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        news = pd.concat([self.get_generic_feeds(), self.get_finnews_news()], ignore_index=True)
        if news.empty:
            return news
        news["Published"] = pd.to_datetime(news["Published"])
        news = news[news["Published"] >= since].drop_duplicates(subset="Link")
        news = news.sort_values("Published", ascending=False)
        news = cap_per_group(news, "Source", self.NEWS_MAX_PER_SOURCE)
        return news.head(self.NEWS_MAX_TOTAL).reset_index(drop=True)

    def get_economics_news(self, since: pd.Timestamp) -> pd.DataFrame:
        """Trading Economics headlines since `since`, newest first.

            Args:
                since (pd.Timestamp): Value used to control or describe since for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        news = self.get_trading_economics_feeds()
        if news.empty:
            return news
        news["Published"] = pd.to_datetime(news["Published"])
        news = news[news["Published"] >= since].sort_values("Published", ascending=False)
        return news.head(self.TE_NEWS_MAX_TOTAL).reset_index(drop=True)

    def get_energy_news(self, since: pd.Timestamp) -> pd.DataFrame:
        """Energy headlines since `since`: dedicated energy feeds plus keyword hits in general news.

            Args:
                since (pd.Timestamp): Value used to control or describe since for this operation.

            Returns:
                pd.DataFrame: DataFrame containing the values and columns described above.
        """
        dedicated = self.get_generic_feeds(self.ENERGY_RSS_FEEDS)
        general = pd.concat(
            [self.get_generic_feeds(), self.get_finnews_news(), self.get_trading_economics_feeds()], ignore_index=True
        )
        if not general.empty:
            pattern = "\\b(?:" + "|".join(self.ENERGY_KEYWORDS) + ")\\b"
            text = general["Title"].fillna("") + " " + general["Summary"].fillna("")
            general = general[text.str.contains(pattern, case=False, regex=True)]
        news = pd.concat([dedicated, general], ignore_index=True)
        if news.empty:
            return news
        news["Published"] = pd.to_datetime(news["Published"])
        news = news[news["Published"] >= since].drop_duplicates(subset="Link")
        def classify(row: pd.Series) -> str:
            """Tag an energy headline with the first matching configured news topic.

                Args:
                    row (pd.Series): Value used to control or describe row for this operation.

                Returns:
                    str: Text result described above.
            """
            text = f"{row.get('Title', '')} {row.get('Summary', '')}".lower()
            for topic, keywords in self.ENERGY_NEWS_TOPICS.items():
                if any(keyword.lower() in text for keyword in keywords):
                    return topic
            return "Energy markets"

        news["Topic"] = news.apply(classify, axis=1)
        news = cap_per_group(news.sort_values("Published", ascending=False), "Source", self.ENERGY_NEWS_MAX_PER_SOURCE)
        return news.head(self.ENERGY_NEWS_MAX_TOTAL).sort_values("Published", ascending=False).reset_index(drop=True)
