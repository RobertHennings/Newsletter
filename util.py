"""Project-level helpers (folders, report window, logging, report-specific data prep).

Generic data helpers (HTTP, caching, number parsing) live in data_loading.py so that module stays standalone."""
import html as html_lib
import logging
import re
from email.message import EmailMessage
from pathlib import Path
from functools import wraps
from io import StringIO
from typing import Any, Callable, Dict, List, Optional, Sequence

import pandas as pd
import requests

import config as cfg
from data_loading import to_number

logger = logging.getLogger("newsletter")


def setup_logging(level: int = logging.INFO) -> None:
    """Configure console logging once for the whole project.

        Args:
            level (int, optional): Value used to control or describe level for this operation. Defaults to logging.INFO.

        Returns:
            None: None. Performs the documented operation without returning a value.
    """
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)-7s %(message)s")


# ----------------------------------------------------------------------------
# Filesystem / dates
# ----------------------------------------------------------------------------
def create_sub_folders(folders: Sequence = cfg.SUB_FOLDERS) -> None:
    """Create all project folders (including parents) if they do not exist.

        Args:
            folders (Sequence, optional): Value used to control or describe folders for this operation. Defaults to cfg.SUB_FOLDERS.

        Returns:
            None: None. Performs the documented operation without returning a value.
    """
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)


def get_report_window(today: Optional[pd.Timestamp] = None) -> Dict[str, Any]:
    """All date boundaries the report needs, computed once at run time.

        Daily edition: today is the issue date. The economic calendar and Eurex window run from
        today through today + COMING_DAYS. ISO week is kept only as a label.

        Keys: today, day_end, horizon_end, week_start (Monday), week_end (Friday 23:59),
        calendar_week, year, news_since, date_label, day_start_tz / day_end_tz / horizon_end_tz.

        Args:
            today (Optional[pd.Timestamp], optional): Value used to control or describe today for this operation. Defaults to None.

        Returns:
            Dict[str, Any]: Dict[str, Any]: Result described above.
    """
    today = (today or pd.Timestamp.now()).normalize()
    day_end = today + pd.Timedelta(hours=23, minutes=59)
    horizon_end = today + pd.Timedelta(days=cfg.COMING_DAYS)
    week_start = today - pd.Timedelta(days=today.weekday())
    week_end = week_start + pd.Timedelta(days=4, hours=23, minutes=59)
    iso = today.isocalendar()
    return {
        "today": today,
        "day_end": day_end,
        "horizon_end": horizon_end,
        "week_start": week_start,
        "week_end": week_end,
        "calendar_week": int(iso[1]),
        "year": int(iso[0]),
        "date_label": f"{today:%d.%m.%Y}",
        "news_since": pd.Timestamp.now() - pd.Timedelta(days=cfg.NEWS_LOOKBACK_DAYS),
        "day_start_tz": today.tz_localize(cfg.TIMEZONE),
        "day_end_tz": day_end.tz_localize(cfg.TIMEZONE),
        "horizon_end_tz": horizon_end.tz_localize(cfg.TIMEZONE),
    }


def email_subject(win: Dict[str, Any]) -> str:
    """Fill EMAIL_SUBJECT placeholders (date, week, year).

        Args:
            win (Dict[str, Any]): Report-window dictionary with the issue date, calendar week, and look-back dates.

        Returns:
            str: Text result described above.
    """
    return cfg.EMAIL_SUBJECT.format(
        date=win["date_label"],
        week=win["calendar_week"],
        year=win["year"],
    )


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------


# ----------------------------------------------------------------------------
# Robustness
# ----------------------------------------------------------------------------


# ----------------------------------------------------------------------------
# DataFrame / text helpers
# ----------------------------------------------------------------------------
def truncate(text: Any, max_chars: int) -> str:
    """Shorten text with an ellipsis.

        Args:
            text (Any): Value used to control or describe text for this operation.
            max_chars (int): Value used to control or describe max chars for this operation.

        Returns:
            str: Text result described above.
    """
    text = "" if text is None else str(text)
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


# ----------------------------------------------------------------------------
# Domain helpers (pure data prep, no I/O)
# ----------------------------------------------------------------------------
def prepare_futures_plot_data(
    data_list: List[pd.DataFrame], data_labels: List[str], days: int = cfg.FUTURES_PLOT_DAYS
) -> pd.DataFrame:
    """Combine MarketWatch price histories into one long frame for plotting.

        Args:
            data_list (List[pd.DataFrame]): Value used to control or describe data list for this operation.
            data_labels (List[str]): Value used to control or describe data labels for this operation.
            days (int, optional): Number of trailing calendar days to include in the requested history. Defaults to cfg.FUTURES_PLOT_DAYS.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
    """
    series = []
    for df, label in zip(data_list, data_labels):
        if df is None or df.empty:
            continue
        close = to_number(df["Close"])
        close.index = pd.to_datetime(df.index, errors="coerce")
        series.append(close.sort_index().rename(label))
    if not series:
        return pd.DataFrame()
    wide = pd.concat(series, axis=1).dropna(how="all").tail(days)
    wide.index = wide.index.strftime("%d-%m-%Y")
    long = wide.reset_index(names="Date").melt(
        id_vars="Date", var_name="Futures", value_name="Futures Prices"
    )
    return long.dropna()


def filter_deliverable_bonds(bonds: pd.DataFrame, products: List[str]) -> pd.DataFrame:
    """Keep only deliverable bonds of the given Eurex products (e.g. FGBL).

        Args:
            bonds (pd.DataFrame): Value used to control or describe bonds for this operation.
            products (List[str]): Value used to control or describe products for this operation.

        Returns:
            pd.DataFrame: DataFrame containing the values and columns described above.
    """
    bonds = bonds.copy()
    bonds.insert(0, "Ticker", bonds["#Contract"].str.split(" ", expand=True)[0])
    bonds = bonds.drop(columns="#Contract")
    return bonds[bonds["Ticker"].isin(products)].reset_index(drop=True)


# ----------------------------------------------------------------------------
# E-mail assembly
# ----------------------------------------------------------------------------
def html_to_text(html: str) -> str:
    """Crude plain-text version of the HTML body (used as the text/plain alternative).

        Args:
            html (str): Value used to control or describe html for this operation.

        Returns:
            str: Text result described above.
    """
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    text = re.sub(r"(?i)</(div|tr|p|h\d)>|<br\s*/?>", "\n", text)
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def build_email_message(
    html: str, images: Dict[str, bytes], subject: str, sender: str, recipients: Sequence[str],
    attachments: Sequence[Path] = (),
) -> EmailMessage:
    """MIME message: text/plain + text/html with inline (cid) chart images + optional attachments (PDF).

        `html` must reference the images as cid:<key> (see styling.embed_images(mode="cid")).
        Save with `path.write_bytes(msg.as_bytes())` to get an .eml draft, or send with smtplib.

        Args:
            html (str): Value used to control or describe html for this operation.
            images (Dict[str, bytes]): Value used to control or describe images for this operation.
            subject (str): Value used to control or describe subject for this operation.
            sender (str): Value used to control or describe sender for this operation.
            recipients (Sequence[str]): Value used to control or describe recipients for this operation.
            attachments (Sequence[Path], optional): Value used to control or describe attachments for this operation. Defaults to ().

        Returns:
            EmailMessage: EmailMessage: Result described above.
    """
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ", ".join(recipients)
    msg.set_content(html_to_text(html))
    msg.add_alternative(html, subtype="html")
    html_part = msg.get_payload()[1]
    for cid, data in images.items():
        html_part.add_related(data, maintype="image", subtype="png", cid=f"<{cid}>")
    for path in attachments:
        msg.add_attachment(Path(path).read_bytes(), maintype="application", subtype="pdf", filename=Path(path).name)
    return msg
