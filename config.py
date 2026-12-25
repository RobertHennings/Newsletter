"""Central configuration for the Financial Markets Newsletter.

Everything that is a setting, a URL, a ticker list or a colour lives here.
No other module hard-codes these values. This module has no project imports,
so every other file may import it safely.
"""

import os
from pathlib import Path

# ----------------------------------------------------------------------------
# PROJECT PATHS
# ----------------------------------------------------------------------------
# Override with the env var NEWSLETTER_HOME, otherwise the folder of this file.
PROJECT_PATH = Path(os.getenv("NEWSLETTER_HOME", Path(__file__).resolve().parent))
GRAPH_DIR = PROJECT_PATH / "Graphs_Logos"  # generated charts + logo
ARCHIVE_DIR = PROJECT_PATH / "Report_Archive"  # finished PDFs
SUB_FOLDERS = [GRAPH_DIR, ARCHIVE_DIR]
LOGO_FILE = GRAPH_DIR / "CAU_Logo.png"  # optional, skipped if missing

# ----------------------------------------------------------------------------
# REPORT META
# ----------------------------------------------------------------------------
REPORT_TITLE = "Financial Markets Newsletter"
REPORT_AUTHOR = "Robert Hennings"
REPORT_AUTHOR_SUBTITLE = "M.Sc. Quantitative Finance"
TIMEZONE = "Europe/Berlin"
# Cover / HTML kicker (PDF cover band and e-mail header)
COVER_KICKER = "DAILY  |  ENERGY & MARKETS"

# Order = order in the PDF. Remove a name to switch a section off.
# Names must match the keys of SECTION_BUILDERS in Newsletter.py
ENABLED_SECTIONS = [
    "energy_dashboard",
    "energy_bias",
    "source_status",
    "exchange_hours",
    "forecast_timeline",
    "event_risk",
    "energy_prices",
    "energy_spreads",
    "energy_risk",
    "ecb_stress",
    "curve_structure",
    "us_fundamentals",
    "gas_storage",
    "lng",
    "positioning",
    "power_dayahead",
    "power_fundamentals",
    "spark_spread",
    "power_generation",
    "power_transition_capture",
    "fuel_prices",
    "ram_prices",
    "power_outlook",
    "entsoe_zones",
    "entsoe_forecasts",
    "entsoe_accuracy",
    "entsoe_flows",
    "entsoe_imbalance",
    "rebase_grid",
    "entsoe_outages",
    "eq_forecasts",
    "eq_accuracy",
    "forecast_surprise",
    "eq_futures",
    "epex_spot",
    "eex_settlements",
    "power_benchmarks",
    "energy_news",
    "economic_calendar",
    "performance",
    "factor_olympics",
    "yield_curve",
    "bund_futures",
    "eurex_events",
    "central_banks",
    "credit",
    "eurex_stats",
    "bond_issuance",
    "euribor",
    "news",
]

# ----------------------------------------------------------------------------
# EMAIL (hook into your existing email client, see send_newsletter())
# ----------------------------------------------------------------------------
SEND_EMAIL = True
EMAIL_RECIPIENTS = ["YY@web.de"]
EMAIL_SUBJECT = "Financial Markets Newsletter - {date}"
EMAIL_BODY = "Please find today's financial markets newsletter attached."
EMAIL_SENDER = "XX@gmail.com"
EMAIL_ATTACH_PDF = True  # attach the PDF to the e-mail in addition to the HTML body
EMAIL_BODY_WIDTH_PX = 680  # content width of the HTML e-mail
HTML_MAX_TABLE_ROWS = (
    30  # default cap for long tables in the HTML body (full table stays in the PDF)
)
HTML_MAX_KB = 98  # Gmail clips messages above about 102 KB of HTML; tables are trimmed step by step to stay below this
HTML_ROW_STEPS = [30, 20, 14, 10, 7, 5]
# Optional built-in SMTP sender (used only if no email_client module is found; password via environment variable)
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = ""
SMTP_PASSWORD_ENV = "NEWSLETTER_SMTP_PASSWORD"

# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; FinanceNewsletter/1.0)"}
HTTP_TIMEOUT = 20

# ----------------------------------------------------------------------------
# NEWS AND RSS FEEDS
# ----------------------------------------------------------------------------
NEWS_LOOKBACK_DAYS = 1  # only show news younger than this (daily edition)
NEWS_MAX_PER_SOURCE = 4  # keeps the PDF table short
NEWS_MAX_TOTAL = 40
NEWS_TITLE_MAX_CHARS = 90
TE_NEWS_MAX_TOTAL = 15

# FinNews library: source label -> FinNews class name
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
# FinNews library: source label -> topics to keep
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
    "Reddit": [
        "$stocks",
        "$news",
        "$stockmarket",
        "$wallstreetbets",
        "$finance",
        "$investing",
    ],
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
# Plain RSS feeds (general finance): source label -> URL
GENERIC_RSS_FEEDS = {
    "Handelsblatt": "https://www.handelsblatt.com/contentexport/feed/finanzen",
    "Capital": "https://www.capital.de/rss",
    "BoerseFrankfurt": "https://api.boerse-frankfurt.de/v1/feeds/news.rss",
    "MarketWatchTopS": "http://www.marketwatch.com/rss/topstories",
}
# Plain RSS feeds (energy): source label -> URL
ENERGY_RSS_FEEDS = {
    "OilPrice": "https://oilprice.com/rss/main",
    "Rigzone": "https://www.rigzone.com/news/rss/rigzone_latest.aspx",
    "EIA Today in Energy": "https://www.eia.gov/rss/todayinenergy.xml",
    "EnergyIntel": "https://www.energyintel.com/rss-feed.rss",
    "CNBC Energy": "https://www.cnbc.com/id/19836768/device/rss/rss.html",
    "Utility Dive": "https://www.utilitydive.com/feeds/news/",
    "Clean Energy Wire": "https://www.cleanenergywire.org/rss.xml",
}
ENERGY_NEWS_MAX_TOTAL = 24
ENERGY_NEWS_MAX_PER_SOURCE = 4
# General news is also scanned for these words to pick up energy stories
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
# Trading Economics
TRADING_ECONOMICS_URL = "https://tradingeconomics.com"
TRADING_ECONOMICS_COUNTRIES = ["World", "Europe", "China", "Germany", "United-Kingdom"]
RSS_COUNTRY_DICT = {  # label -> Trading Economics URL slug
    "USA": "united-states",
    "Europe": "european-union",
    "China": "china",
    "Russia": "russia",
    "Germany": "germany",
    "United-Kingdom": "united-kingdom",
    "World": "world",
}
# Eurex
EUREX_FEED_URL = "https://www.eurex.com/ex-en/trade/trading-calendar/2800!tc-rss"
EUREX_INSTRUMENTS = [
    "Three-Month EURIBOR Futures",
    "Options on Three-Month EURIBOR Futures",
    "ETF options",
    "FX derivatives",
    "options on fixed income futures (standard expiration)",
    "Options on Three-Month EURIBOR Futures (standard)",
    "fixed income futures",
]
EUREX_FILTER_MODE = "Instrument"  # "Instrument" or "Week"
EUREX_EVENT_HORIZON_DAYS = 30  # Eurex Events section lookahead (expiries are monthly)
EUREX_DELIVERABLE_BONDS_URL = (
    "https://www.eurex.com/resource/blob/2845860/f4985c36fead0455ec7e29334d7279c1/"
    "data/deliverable-bonds-and-conversion-factors.csv"
)
EUREX_STATS_URL = "https://www.eurex.com/ex-en/data/statistics/market-statistics-online"
EUREX_PRODUCTS = ["FGBL", "FGBS", "FGBM"]
EUREX_STATS_PRODUCT_GROUPS = [
    "Interest Rates",
    "Equity",
    "Equity Index",
    "Dividends",
    "FX",
    "Volatility",
]

# ----------------------------------------------------------------------------
# ECONOMIC CALENDAR
# ----------------------------------------------------------------------------
ECONOMIC_CALENDAR_URL = "https://economic-calendar.tradingview.com/events"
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
COMING_DAYS = 2  # economic calendar: today plus this many days (exclusive of the far bound)
EVENT_RISK_DAYS = 7  # event-risk section horizon (calendar days from today)
INCLUDE_IMPORTANCE = ["Top", "Middle"]
IMPORTANCE_MAPPING = {"Top": 1, "Middle": 0, "Less": -1}
IMPORTANCE_STARS = {1: "***", 0: "**", -1: "*"}
ECON_CALENDAR_COLUMNS = [
    "Date",
    "Time",
    "Title",
    "Country",
    "Period",
    "Previous",
    "Forecast",
    "Imp",
]
ECON_CALENDAR_COL_WIDTHS_INCH = [0.6, 0.45, 2.6, 0.55, 0.75, 0.7, 0.7, 0.4]

# ----------------------------------------------------------------------------
# MARKET DATA (Yahoo Finance)
# ----------------------------------------------------------------------------
YF_TICKER_DICT = {  # general overview, not used by default
    "DAX": "^GDAXI",
    "S&P 500": "^GSPC",
    "Dow Jones": "^DJI",
    "Euro StoXX 50": "FEZ",
    "Russel 2000": "^RUT",
    "MSCI ACWI": "ACWI",
    "Copper": "HG=F",
    "Gold": "GC=F",
    "Silver": "SI=F",
    "Nikkei 225": "^N225",
    "ASX-200": "^AXJO",
    "Brent": "BZ=F",
    "Crude Oil": "CL=F",
    "Nasdaq": "^IXIC",
    "CAC 40": "^FCHI",
    "CBOE Volatility Index": "^VIX",
    "FTSE 100": "^FTSE",
    "Euronext 100": "^N100",
    "Hang Seng Index": "^HSI",
    "Yen": "FXY",
    "Euro": "FXE",
    "Pounds": "FXB",
    "EUR/USD": "EURUSD=X",
    "USD/JPY": "JPY=X",
}
YF_GLOBAL_STOCKS_DICT = {
    "USA": "SPY",
    "China": "MCHI",
    "Japan": "EWJ",
    "Europe": "IEUR",
    "Germany": "EWG",
    "United-Kingdom": "EWU",
    "France": "EWQ",
    "Italy": "EWI",
    "Switzerland": "EWL",
    "Singapore": "EWS",
    "South-Korea": "EWY",
    "Hong-Kong": "EWH",
    "Australia": "EWA",
    "India": "INDY",
    "Mexico": "EWW",
    "Emerging Markets": "EEM",
    "BRIC": "BKF",
    "Canada": "EWC",
}
YF_GLOBAL_MACRO_DICT = {
    "US Treasury 20 YR Bond": "UTWY",
    "US Dollar FX": "UUP",
    "WTI Oil": "USO",
    "Gold": "GLD",
    "Commodities": "DBC",
    "JPY FX": "FXY",
    "EUR FX": "FXE",
    "JPY/EUR": "JPYEUR=X",
    "Copper": "CPER",
    "Softs": "AIGS.L",
    "Agriculture": "DBA",
    "Ethereum (Crypto Spot)": "ETH-EUR",
    "Bitcoin (Crypto Spot)": "BTC-EUR",
}
YF_SECTORS_DICT = {
    "Energy": "XLE",
    "Financial": "XLF",
    "Health Care": "XLV",
    "Technology": "XLK",
    "Consumer Discretionary": "XLY",
    "Industrials": "XLI",
    "Materials": "XLB",
    "Consumer Staples": "XLP",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Communication": "XLC",
}
YF_SMART_BETA = {
    "S&P 500 Equal Weight": "EUSA",
    "Mega Cap": "DIA",
    "Large Cap": "IVV",
    "Mid Cap": "MDY",
    "Small Cap": "IWM",
    "Micro Cap": "IWC",
    "High Volatility": "IVW",
    "Growth": "IWF",
    "High Beta": "SPHB",
    "Quality": "QUS",
    "Value": "IVE",
    "Low Beta": "PBP",
    "Low Volatility": "SPLV",
    "High Dividend": "HDV",
    "Size": "SIZE",
    "Inflation": "TIP",
    "Unprofitable Stocks": "ARKK",
    "Deflation": "BNDD",
}
# One entry per table block; each maps section title -> ticker dict
PERFORMANCE_GROUPS = [
    {"GLOBAL STOCKS": YF_GLOBAL_STOCKS_DICT, "GLOBAL MACRO": YF_GLOBAL_MACRO_DICT},
    {"SECTORS": YF_SECTORS_DICT, "SMART BETA": YF_SMART_BETA},
]
PERFORMANCE_ROUND = 2

# Energy complex (Yahoo Finance): display name -> ticker
ENERGY_FUTURES = {
    "Brent Crude (USD/bbl)": "BZ=F",
    "WTI Crude (USD/bbl)": "CL=F",
    "Henry Hub Gas (USD/MMBtu)": "NG=F",
    "TTF Gas (EUR/MWh)": "TTF=F",
    "Heating Oil (USD/gal)": "HO=F",
    "RBOB Gasoline (USD/gal)": "RB=F",
    "Carbon ETC (CO2.L)": "CO2.L",
}
ENERGY_EQUITIES = {
    "Energy Sector (XLE)": "XLE",
    "Oil & Gas E&P (XOP)": "XOP",
    "Clean Energy (ICLN)": "ICLN",
    "Uranium (URA)": "URA",
    "Carbon Credits (KRBN)": "KRBN",
}
ENERGY_PERFORMANCE_GROUP = {
    "ENERGY FUTURES": ENERGY_FUTURES,
    "ENERGY EQUITIES": ENERGY_EQUITIES,
}
# Headline tiles on the dashboard page (names must exist in ENERGY_FUTURES)
KPI_TILES = [
    "Brent Crude (USD/bbl)",
    "WTI Crude (USD/bbl)",
    "Henry Hub Gas (USD/MMBtu)",
    "TTF Gas (EUR/MWh)",
]
ENERGY_REBASE_DAYS = 90  # window of the rebased price chart
# Directional bias scorecard: energy future -> curve label / CFTC market / EIA storage series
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
ENERGY_REBASE_NAMES = [
    "Brent Crude (USD/bbl)",
    "TTF Gas (EUR/MWh)",
    "Henry Hub Gas (USD/MMBtu)",
    "Carbon ETC (CO2.L)",
]
SPREAD_HISTORY_DAYS = 180
MWH_PER_MMBTU = 0.293071  # for converting TTF (EUR/MWh) to USD/MMBtu
EURUSD_TICKER = "EURUSD=X"
# Energy-Charts (Fraunhofer ISE), free and key-less
ENERGY_CHARTS_URL = "https://api.energy-charts.info"
POWER_BIDDING_ZONE = "DE-LU"
POWER_COUNTRY = "de"
POWER_GENERATION_DAYS = 14
POWER_GENERATION_GROUPS = {  # display group -> Energy-Charts production types
    "Wind": ["Wind onshore", "Wind offshore"],
    "Solar": ["Solar"],
    "Hydro": ["Hydro Run-of-River", "Hydro water reservoir"],
    "Biomass": ["Biomass"],
    "Lignite": ["Fossil brown coal / lignite"],
    "Hard coal": ["Fossil hard coal"],
    "Gas": ["Fossil gas", "Fossil coal-derived gas"],
    "Other": ["Fossil oil", "Geothermal", "Waste", "Other"],
}
POWER_CAPACITY_TARGETS_GW = {"Solar": 215.0, "Wind onshore": 115.0, "Wind offshore": 30.0}
POWER_CAPACITY_TARGET_YEAR = 2030

# --- Energy analytics -------------------------------------------------------
ANALYTICS_HISTORY_DAYS = 800  # Yahoo history used for volatility and range statistics
FACTOR_HISTORY_DAYS = 1900
FACTOR_TICKERS = {
    "Small cap": "IWM",
    "Large cap": "IVV",
    "Momentum": "MTUM",
    "Value": "VLUE",
    "Quality": "QUAL",
    "Low volatility": "USMV",
    "Profitability": "SPHQ",
    "Broad market (benchmark)": "SPY",
}
VOL_WINDOW = 20  # trading days for realised volatility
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
# EIA weekly stocks (keyless xls files): label -> (area, series id, divisor, unit)
EIA_URL = "https://www.eia.gov/dnav/{area}/hist_xls/{series}w.xls"
EIA_SERIES = {
    "US Crude Stocks ex SPR": ("pet", "WCESTUS1", 1000.0, "mb"),
    "Cushing Crude Stocks": ("pet", "W_EPC0_SAX_YCUOK_MBBL", 1000.0, "mb"),
    "US Motor Gasoline Stocks": ("pet", "WGTSTUS1", 1000.0, "mb"),
    "US Distillate Stocks": ("pet", "WDISTUS1", 1000.0, "mb"),
    "US Natural Gas Storage (L48)": ("ng", "NW2_EPG0_SWO_R48_BCF", 1.0, "Bcf"),
}
EIA_BAND_SERIES = [
    "US Crude Stocks ex SPR",
    "US Natural Gas Storage (L48)",
]  # charted vs 5y range
EIA_BAND_YEARS = 5
# CFTC disaggregated futures-only report, managed money
CFTC_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
ECB_CISS_FALLBACK_URL = "https://api.db.nomics.world/v22/series/ECB/CISS/D.U2.Z0Z.4F.EC.SS_CIN.IDX"
INFRANODE_FUEL_CITY = "kiel"
INFRANODE_FUEL_URL = "https://infranode.dev/api/v1/cities/{city}/fuel-prices"
ESMA_COT_HISTORY_YEARS = 3
CFTC_MARKETS = {
    "WTI (NYMEX)": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
    "Brent (NYMEX)": "BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE",
    "Henry Hub (NYMEX)": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "RBOB Gasoline": "GASOLINE RBOB - NEW YORK MERCANTILE EXCHANGE",
    "NY Harbor ULSD": "NY HARBOR ULSD - NEW YORK MERCANTILE EXCHANGE",
}
CFTC_PLOT_MARKETS = ["WTI (NYMEX)", "Henry Hub (NYMEX)"]
CFTC_HISTORY_YEARS = 3
# Exchange opening hours (regular sessions, no holidays): exchange timezone ->
# (market label, [(open, close)] in local time). An end <= start crosses midnight;
# sessions listed under weekday 6 (Sunday) cover the Sunday-evening Globex/ICE re-open.
EXCHANGE_HOURS = {
    "Europe/Berlin": [
        ("EPEX intraday (continuous)", {0: [("00:00", "24:00")], 1: [("00:00", "24:00")], 2: [("00:00", "24:00")], 3: [("00:00", "24:00")], 4: [("00:00", "24:00")], 5: [("00:00", "24:00")], 6: [("00:00", "24:00")]}),
        ("EEX power futures", {0: [("08:00", "18:00")], 1: [("08:00", "18:00")], 2: [("08:00", "18:00")], 3: [("08:00", "18:00")], 4: [("08:00", "18:00")]}),
        ("Eurex futures", {0: [("08:00", "22:00")], 1: [("08:00", "22:00")], 2: [("08:00", "22:00")], 3: [("08:00", "22:00")], 4: [("08:00", "22:00")]}),
        ("Xetra / Euronext / SIX", {0: [("09:00", "17:30")], 1: [("09:00", "17:30")], 2: [("09:00", "17:30")], 3: [("09:00", "17:30")], 4: [("09:00", "17:30")]}),
    ],
    "Europe/London": [
        ("ICE Brent", {0: [("01:00", "23:00")], 1: [("01:00", "23:00")], 2: [("01:00", "23:00")], 3: [("01:00", "23:00")], 4: [("01:00", "23:00")], 6: [("23:00", "24:00")]}),
        ("LSE", {0: [("08:00", "16:30")], 1: [("08:00", "16:30")], 2: [("08:00", "16:30")], 3: [("08:00", "16:30")], 4: [("08:00", "16:30")]}),
        ("LME metals (electronic)", {0: [("01:00", "19:00")], 1: [("01:00", "19:00")], 2: [("01:00", "19:00")], 3: [("01:00", "19:00")], 4: [("01:00", "19:00")]}),
    ],
    "America/New_York": [
        ("NYSE / Nasdaq (core)", {0: [("09:30", "16:00")], 1: [("09:30", "16:00")], 2: [("09:30", "16:00")], 3: [("09:30", "16:00")], 4: [("09:30", "16:00")]}),
        ("US equities overnight (23/5)", {0: [("21:00", "04:00")], 1: [("21:00", "04:00")], 2: [("21:00", "04:00")], 3: [("21:00", "04:00")], 4: [("21:00", "04:00")], 6: [("21:00", "04:00")]}),
        ("CME Globex (WTI, Henry Hub)", {0: [("18:00", "17:00")], 1: [("18:00", "17:00")], 2: [("18:00", "17:00")], 3: [("18:00", "17:00")], 4: [("18:00", "17:00")], 6: [("18:00", "24:00")], 5: [("00:00", "17:00")]}),
    ],
    "Asia/Shanghai": [
        ("China futures (day)", {0: [("09:00", "15:00")], 1: [("09:00", "15:00")], 2: [("09:00", "15:00")], 3: [("09:00", "15:00")], 4: [("09:00", "15:00")]}),
        ("China futures (night)", {0: [("21:00", "23:00")], 1: [("21:00", "23:00")], 2: [("21:00", "23:00")], 3: [("21:00", "23:00")], 4: [("21:00", "23:00")]}),
    ],
}
# Intraday deadlines shown under the session strip (time, Berlin-local label).
EXCHANGE_DEADLINES = [
    ("12:00", "EPEX SDAC day-ahead gate closure (D-1)"),
    ("12:45", "EPEX SDAC preliminary results (approx.)"),
    ("15:00", "EPEX intraday auction IDA 1 closes (D-1)"),
    ("22:00", "EPEX intraday auction IDA 2 closes (D-1)"),
]
# Library-backed calendars (free, offline data): market label -> (library, calendar name).
# Markets not listed here (and any library failure) fall back to EXCHANGE_HOURS above.
EXCHANGE_CALENDAR_SOURCES = {
    "Xetra / Euronext / SIX": ("exchange_calendars", "XETR"),
    "Eurex futures": ("exchange_calendars", "XEUR"),
    "EEX power futures": ("exchange_calendars", "XEEE"),
    "NYSE / Nasdaq (core)": ("exchange_calendars", "XNYS"),
    "LSE": ("exchange_calendars", "XLON"),
    "China futures (day)": ("exchange_calendars", "XSHG"),
    "CME Globex (WTI, Henry Hub)": ("pandas_market_calendars", "CMEGlobex_EnergyAndMetals"),
    "China futures (night)": ("pandas_market_calendars", "SHFE_PreciousMetals"),
}
# Fallback times for markets without a usable library calendar (verified Dec 2026):
# ICE Brent via the ICE US calendar (20:01–18:00 ET) is used only for holidays,
# with the London session (01:00–23:00) as the displayed hours.
EXCHANGE_FALLBACK = {
    "ICE Brent": ("Europe/London", {0: [("01:00", "23:00")], 1: [("01:00", "23:00")], 2: [("01:00", "23:00")], 3: [("01:00", "23:00")], 4: [("01:00", "23:00")], 6: [("23:00", "24:00")]}),
    "LME metals (electronic)": ("Europe/London", {0: [("01:00", "19:00")], 1: [("01:00", "19:00")], 2: [("01:00", "19:00")], 3: [("01:00", "19:00")], 4: [("01:00", "19:00")]}),
    "US equities overnight (23/5)": ("America/New_York", {0: [("21:00", "04:00")], 1: [("21:00", "04:00")], 2: [("21:00", "04:00")], 3: [("21:00", "04:00")], 4: [("21:00", "04:00")], 6: [("21:00", "04:00")]}),
}
# Forecast publication windows (UTC dissemination ranges per cycle, converted to Berlin
# at build time): label -> (cycles in UTC hours, [start offset h, end offset h] after cycle).
# Sources: ECMWF dissemination schedule; NCEP GFS production stats; DWD ICON via Open-Meteo.
FORECAST_UPDATE_WINDOWS = {
    "ECMWF IFS": ([0, 6, 12, 18], (5.75, 7.57)),
    "GFS": ([0, 6, 12, 18], (3.5, 5.2)),
    "ICON-EU/D2 (Open-Meteo)": ([0, 3, 6, 9, 12, 15, 18, 21], (1.5, 2.5)),
}
# Fixed Berlin-local market events on the timeline: (label, weekday Mon=0..Sun=6 or None, "HH:MM")
FORECAST_TIMELINE_EVENTS = [
    ("EPEX SDAC gate closure", None, "12:00"),
    ("EPEX SDAC results (approx.)", None, "12:45"),
    ("EPEX IDA 1 closes (D-1)", None, "15:00"),
    ("EPEX IDA 2 closes (D-1)", None, "22:00"),
    ("EIA petroleum inventories", 2, "16:30"),
    ("EIA natural gas storage", 3, "16:30"),
    ("CFTC Commitments of Traders", 4, "21:30"),
    ("Baker Hughes rig count", 4, "19:00"),
]
# Power analytics (Germany)
POWER_FUNDAMENTALS_DAYS = 60
POWER_STATS_WINDOWS = [7, 30, 90]
SPARK_HISTORY_DAYS = 120
GAS_PLANT_EFFICIENCY = 0.55  # CCGT net efficiency for the spark spread
GAS_CO2_T_PER_MWH_TH = 0.202  # tCO2 per MWh thermal gas
CARBON_PRICE_TICKER = (
    "CO2.L"  # proxy for EUA; replace with a real EUA front-month feed if available
)
POWER_OUTLOOK_DAYS = 1  # Energy-Charts publishes the forecast of the current day only
WEATHER_FORECAST_DAYS = 7  # Open-Meteo based wind / solar / temperature outlook
WIND_CAPACITY_GW = (
    76.0  # installed German wind capacity used to scale the weather index
)
SOLAR_CAPACITY_GW = 115.0

# Computer RAM prices: free GeniusTechLab/MemoryIndex JSON feed (CC BY 4.0, attribution in the section source note)
RAM_PRICE_HISTORY_URL = "https://geniustechlab.com/data/ram-prices-history.json"
RAM_PRICE_SERIES = {
    "RTL-16G": "Retail DDR5 16GB module",
    "RTL-32G": "Retail DDR5 32GB kit (2x16GB)",
    "RTL-64G": "Retail DDR5 64GB kit (2x32GB)",
    "DDR5-16G": "DDR5 16Gb spot chip",
    "DDR4-16G": "DDR4 16Gb spot chip",
    "DDR4-8G": "DDR4 8Gb spot chip",
}
RAM_PRICE_DAYS = 365

# ----------------------------------------------------------------------------
# API-KEY SOURCES: put the keys into the environment or a .env file (see .env.example); sections without a key are
# skipped with an info message. Nothing else has to be changed to switch them on.
# ----------------------------------------------------------------------------
GAS_STORAGE_REGIONS = {
    "EU": "eu",
    "Germany": "DE",
    "Netherlands": "NL",
    "Italy": "IT",
    "France": "FR",
    "Austria": "AT",
}
GAS_STORAGE_PLOT_REGIONS = ["EU", "Germany"]  # seasonal band charts
ENTSOE_HOME_ZONE = "DE-LU"
ENTSOE_PRICE_ZONES = ["DE-LU", "FR", "NL", "BE", "AT", "PL", "DK1", "CZ"]
REBASE_ENTITY = "DE-LU"
REBASE_PROVIDER = "entsoe"
REBASE_HISTORY_DAYS = 3
REBASE_SERIES = {
    "Day-ahead price": "price.day_ahead.day_ahead_auction_price",
    "Load": "consumption.realised_load.total_load",
    "Wind onshore": "production.realised_output.actual_generation_per_type.wind_onshore",
    "Solar": "production.realised_output.actual_generation_per_type.solar",
}
LNG_REGIONS = {
    "EU": "eu",
    "Germany": "DE",
    "Netherlands": "NL",
    "France": "FR",
    "Spain": "ES",
    "Italy": "IT",
}
GAS_OUTLOOK_TARGETS = (
    ("1 Feb", 2, 1),
    ("1 Mar", 3, 1),
    ("1 Apr", 4, 1),
)  # storage outlook dates (label, month, day)
ENTSOE_FLOW_NEIGHBORS = [
    "FR",
    "NL",
    "BE",
    "AT",
    "PL",
    "CZ",
    "DK1",
    "CH",
]  # borders of the home zone to report
ENTSOE_OUTAGE_MIN_MW = 300  # smallest generation outage listed
ENTSOE_OUTAGE_DAYS_AHEAD = 14
# Energy Quantified: each value is either an exact curve name or a search phrase; the loader resolves it against the
# curves your key can read (EQ.search_curves("wind") lists them). Curves your key cannot read are skipped.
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
EQ_FORECAST_TAG = (
    "ec"  # weather model of the day-ahead accuracy check (ec = ECMWF, gfs = NOAA)
)
EQ_SPOT_SEARCH = "DE Price Spot EUR/MWh EPEX"
EQ_SPOT_HISTORY_DAYS = 90
EQ_SPOT_FREQUENCY = "PT1H"
EQ_POWER_BENCHMARK_DAYS = 365
EQ_EEX_OHLC_CURVES = {
    "EEX DE Base": "DE Futures Power Base EUR/MWh EEX OHLC",
    "EEX DE Peak": "DE Futures Power Peak EUR/MWh EEX OHLC",
}
EQ_OHLC_CURVES = {  # gas / carbon curves
    "TTF gas": "ttf futures natural gas ohlc",
    "EUA carbon": "eua futures carbon ohlc",
}
EQ_FORWARD_STRIP = {
    "Month": 4,
    "Quarter": 4,
    "Year": 3,
}  # how many contracts per period type the table shows
# Industry-grade upgrades: instrument -> EQ settlement curve (front sections prefer
# exchange settlements over Yahoo proxies when the EQ key/subscription allows).
SETTLEMENT_CURVE_MAP = {
    "TTF Gas (EUR/MWh)": "TTF gas",
    "Carbon ETC (CO2.L)": "EUA carbon",
}
BIAS_BACKTEST_DAYS = 800  # trend-core walk-forward history (Yahoo continuous closes)
BIAS_BACKTEST_COST_BPS = 2.0  # round-trip cost assumption per signal change, in bps of notional
BIAS_BACKTEST_HORIZONS = [5, 20]  # trading days for forward-return stats
CONTRACT_LIQUIDITY_MONTHS = 12  # listed months shown per commodity in the liquidity table
FORECAST_REVISION_DAYS = 7  # horizon for run-to-run revision deltas (EQ instances)
OPTIONS_EVENT_TAG = "futures"  # placeholder; event premium uses the 7d tenor vs 30d ATM (no event calendar consumed)

# Commodity futures curves (Yahoo): label -> contract root, quoted on NYMEX
COMMODITY_FUTURES = {"Crude Oil (WTI)": "CL", "Nat. Gas (Henry Hub)": "NG"}
COMMODITY_CURVE_YEARS = 2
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

# ----------------------------------------------------------------------------
# BONDS / RATES
# ----------------------------------------------------------------------------
# Central bank rates: BIS data portal (free). Ratings: Wikipedia lists. Credit spreads, US curve: FRED (no key needed).
CENTRAL_BANK_AREAS = {  # label -> BIS area code
    "Euro area (ECB)": "XM",
    "United States (Fed)": "US",
    "United Kingdom (BoE)": "GB",
    "Japan (BoJ)": "JP",
    "Switzerland (SNB)": "CH",
    "Canada (BoC)": "CA",
    "Sweden (Riksbank)": "SE",
    "Norway (Norges Bank)": "NO",
}
CREDIT_RATING_COUNTRIES = [
    "Germany",
    "France",
    "Italy",
    "United States",
    "United Kingdom",
    "Japan",
]
FRED_CREDIT_SERIES = {  # label -> FRED series id (option-adjusted spreads, converted to bp)
    "US investment grade (ICE BofA OAS)": "BAMLC0A0CM",
    "US high yield (ICE BofA OAS)": "BAMLH0A0HYM2",
    "Euro high yield (ICE BofA OAS)": "BAMLHE00EHYIOAS",
    "Emerging markets corporates (OAS)": "BAMLEMCBPIOAS",
}

ECB_YIELD_CURVE_URL = (
    "https://data-api.ecb.europa.eu/service/data/YC/B.U2.EUR.4F.G_N_A.SV_C_YM"
)
ECB_CURVE_MATURITIES = [
    "3M",
    "6M",
    "1Y",
    "2Y",
    "3Y",
    "5Y",
    "7Y",
    "10Y",
    "15Y",
    "20Y",
    "30Y",
]

MARKET_WATCH_URL = "https://www.marketwatch.com/investing/"
MARKET_WATCH_YEARS = 1
# Bund / Schatz / Bobl futures: MarketWatch blocks automated access (bot protection), so by default the German
# curve is shown through liquid government bond ETFs on Yahoo. Set "marketwatch" if you have a working session / proxy.
BUND_FUTURES_SOURCE = "proxy"  # "proxy" | "marketwatch"
BUND_PROXY_TICKERS = {
    "Schatz proxy (EUR govt 1-3y)": "IBGS.AS",
    "Bund proxy (EUR govt 7-10y)": "IBGM.AS",
    "Buxl proxy (EUR govt 15-30y)": "IBGL.AS",
}
BUND_PROXY_DAYS = 90
FUTURES_PLOT_DAYS = 21  # business days shown in the futures chart
GER_FUTURES_DICT = {
    "Dax Future": "dax00",
    "Euro Bund Future": "fgbl00",
    "Euro Schatz Future": "fgbs00",
    "Euro Bobl Future": "fgbm00",
}
BUND_FUTURES_PLOT = {  # chart label -> key in GER_FUTURES_DICT
    "Bund Future": "Euro Bund Future",
    "Schatz Future": "Euro Schatz Future",
    "Bobl Future": "Euro Bobl Future",
}
GER_BOND_DICT = {
    f"GER {label} Bond": f"tmbmkde-{code}"
    for label, code in [
        ("3 Month", "03m"),
        ("6 Month", "06m"),
        ("1 Year", "01y"),
        ("2 Year", "02y"),
        ("3 Year", "03y"),
        ("4 Year", "04y"),
        ("5 Year", "05y"),
        ("6 Year", "06y"),
        ("7 Year", "07y"),
        ("8 Year", "08y"),
        ("9 Year", "09y"),
        ("10 Year", "10y"),
        ("15 Year", "15y"),
        ("20 Year", "20y"),
        ("25 Year", "25y"),
        ("30 Year", "30y"),
    ]
}
GER_ISSUANCE_URL = "https://www.deutsche-finanzagentur.de/en/federal-securities/issuances/issuance-calendar"
GER_ISSUANCE_ROWS = 12
EURIBOR_URL = "https://www.euribor-rates.eu/de/aktuelle-euribor-werte/"
# ----------------------------------------------------------------------------
# STYLING
# ----------------------------------------------------------------------------
# Pick a preset with THEME_NAME, or add your own entry to THEMES (copy one and change the hex values).
# Optional one-off tweaks without a new preset: THEME_OVERRIDES = {"brand": "#c0392b"}.
THEME_NAME = "navy_magenta"
THEME_OVERRIDES: dict = {}
_BASE_THEME = {
    "primary": "#0b1f3a",  # titles, table headers, cover band, first chart colour
    "brand": "#9b0a7d",  # accent: rules, links, highlights, second chart colour
    "teal": "#1f7a8c",  # third chart colour, wind
    "orange": "#e07a1f",  # fourth chart colour, gas
    "gold": "#c9a227",  # sixth chart colour
    "neutral": "#8a8f98",  # fifth chart colour, muted text
    "neutral_light": "#a3a8b0",  # reference series (history, "other")
    "grey_dark": "#4a4f57",
    "zebra": "#f3f4f6",  # alternate table rows
    "grid": "#e3e5e8",  # table lines
    "text": "#1c1f24",  # body text
    "header_text": "#ffffff",  # text on primary-coloured bands
    "cover_kicker": "#c9cfd8",  # small caps line on the cover
    "cover_sub": "#e6e9ee",  # sub-title on the cover
    "page_bg": "#eceef1",  # e-mail background around the 'paper'
    "paper": "#ffffff",
    "highlight": "#fdecd2",  # highlighted table rows (today, key events)
    "axis": "#9aa0a8",  # chart axes and zero lines
    "positive_bg": "#d6f0dc",
    "negative_bg": "#f8d3cf",
    "positive_text": "#1b7f3b",
    "negative_text": "#b3261e",
    "solar": "#e8b923",
    "hydro": "#5aa9e6",
    "biomass": "#6b8e23",
    "lignite": "#6b4f3a",
    "hard_coal": "#2b2b2b",
}
THEMES: dict = {
    "navy_magenta": {},
    "graphite_teal": {
        "primary": "#1f2933",
        "brand": "#0e7c86",
        "teal": "#2f6f9f",
        "orange": "#d9822b",
        "gold": "#b8a04a",
        "zebra": "#f4f6f7",
        "page_bg": "#e9edef",
        "highlight": "#e3f1f2",
        "cover_kicker": "#b9c4cc",
    },
    "corporate_blue": {
        "primary": "#12355b",
        "brand": "#d1495b",
        "teal": "#2e86ab",
        "orange": "#edae49",
        "gold": "#8d99ae",
        "zebra": "#f2f6fa",
        "page_bg": "#e8eef5",
        "highlight": "#fff1d6",
        "cover_kicker": "#b8c7da",
    },
    "forest_amber": {
        "primary": "#17372b",
        "brand": "#c77d0a",
        "teal": "#2a7f62",
        "orange": "#d1603d",
        "gold": "#8a9a5b",
        "zebra": "#f4f6f2",
        "page_bg": "#eaeee8",
        "highlight": "#fbeccb",
        "cover_kicker": "#bccbc2",
    },
}
THEME: dict = {**_BASE_THEME, **THEMES[THEME_NAME], **THEME_OVERRIDES}

# Legacy names, derived from THEME (existing code and your own sections can keep using them)
NAVY, BRAND_COLOR, TEAL, ORANGE = (
    THEME["primary"],
    THEME["brand"],
    THEME["teal"],
    THEME["orange"],
)
GREY_DARK, GREY_LIGHT, GRID_COLOR = THEME["grey_dark"], THEME["zebra"], THEME["grid"]
POSITIVE_COLOR, NEGATIVE_COLOR = THEME["positive_bg"], THEME["negative_bg"]
POSITIVE_TEXT, NEGATIVE_TEXT = THEME["positive_text"], THEME["negative_text"]
HEADER_COLOR = NAVY
DEFAULT_COLOR_SEQUENCE = [
    NAVY,
    BRAND_COLOR,
    TEAL,
    ORANGE,
    THEME["neutral"],
    THEME["gold"],
]
CUSTOM_COLOR_MAP = {
    "Last": BRAND_COLOR,
    "1M Ago": NAVY,
    "6M Ago": THEME["neutral_light"],
}
FUTURES_COLOR_MAP = {
    "Bund Future": BRAND_COLOR,
    "Schatz Future": NAVY,
    "Bobl Future": THEME["neutral_light"],
}
EUREX_STATS_COLOR_MAP = {"Traded contracts": BRAND_COLOR, "Open interest": NAVY}
POWER_COLOR_MAP = {
    "Wind": TEAL,
    "Solar": THEME["solar"],
    "Hydro": THEME["hydro"],
    "Biomass": THEME["biomass"],
    "Lignite": THEME["lignite"],
    "Hard coal": THEME["hard_coal"],
    "Gas": ORANGE,
    "Other": THEME["neutral_light"],
}
CHART_WIDTH, CHART_HEIGHT, CHART_SCALE = 685, 380, 2
REPORT_DISCLAIMER = (
    "For information only, not investment advice. Sources: Yahoo Finance, Energy-Charts, ECB, "
    "TradingView, Eurex. Data may be delayed."
)
ENERGY_EVENT_KEYWORDS = [
    "crude",
    "oil",
    "gas",
    "gasoline",
    "distillate",
    "eia",
    "opec",
    "baker hughes",
    "rig",
    "energy",
    "refinery",
    "heating",
    "hydrogen",
    "battery",
    "carbon capture",
    "renewables",
    "solar power",
    "wind power",
    "electric vehicle",
    "nuclear power",
    "power grid",
    "electricity market",
    "gas pipeline",
    "oil inventory",
    "crude inventory",
    "lng terminal",
    "energy security",
    "sanctions",
    "refining",
    "jet fuel",
    "biofuel",
    "geothermal",
    "carbon price",
    "emissions trading",
]
ENERGY_NEWS_TOPICS = {
    "Oil & refining": ["oil", "crude", "brent", "opec", "refinery", "refining", "gasoline", "diesel", "jet fuel"],
    "Gas & LNG": ["natural gas", "lng", "ttf", "pipeline", "gas storage", "gas", "henry hub"],
    "Power & renewables": ["power", "electricity", "wind", "solar", "renewable", "grid", "battery", "nuclear", "hydrogen", "geothermal"],
    "Carbon & climate": ["carbon", "emission", "climate", "carbon capture"],
    "Policy & security": ["sanction", "energy security", "policy", "regulation", "tariff"],
}
