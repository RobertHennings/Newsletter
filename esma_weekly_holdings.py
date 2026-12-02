"""Client for ESMA's Commodities Derivatives Weekly Position Reports."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from io import StringIO
from typing import ClassVar

import pandas as pd
import requests
from requests import Session


class EsmaWeeklyHoldings:
    """Download and normalize historical ESMA weekly holdings reports.

    The ESMA register stores one report date per record and returns CSV from
    its search endpoint.  ``fetch_reports`` queries each Friday in the
    requested inclusive range and follows the endpoint's pagination.
    """

    SEARCH_URL: ClassVar[str] = (
        "https://registers.esma.europa.eu/publication/searchRegister/doMainSearch"
    )
    REGISTER: ClassVar[str] = "esma_registers_coder58"
    DEFAULT_PAGE_SIZE: ClassVar[int] = 500
    REPORTING_INSTRUCTIONS_URL: ClassVar[str] = (
        "https://www.esma.europa.eu/sites/default/files/2025-09/"
        "ESMA65-955014868-14991_CODER_Weekly_Position_Data_Reporting_Instructions.pdf"
    )
    IMPLEMENTING_REGULATION_URL: ClassVar[str] = (
        "https://eur-lex.europa.eu/eli/reg_impl/2017/1093/oj"
    )
    MIFID_II_URL: ClassVar[str] = "https://eur-lex.europa.eu/eli/dir/2014/65/oj"

    _STATIC_COLUMNS: ClassVar[dict[str, str]] = {
        "wp_refdt": "report_date",
        "wp_pubdt": "publication_datetime",
        "tv_name": "trading_venue",
        "tv_mic": "trading_venue_mic",
        "wp_sts": "report_status",
        "wp_vpcode": "venue_product_code",
        "wp_cednm": "contract_name",
        "wp_munit": "position_quantity_unit",
        "wp_refdt_0": "report_date",
        "wp_pubdt_0": "publication_datetime",
        "tv_name_0": "trading_venue",
        "tv_mic_0": "trading_venue_mic",
        "wp_sts_0": "report_status",
        "wp_vpcode_0": "venue_product_code",
        "wp_cednm_0": "contract_name",
        "wp_munit_0": "position_quantity_unit",
        "wp_rptype": "report_type",
        "wp_rptype_0": "report_type",
        "timestamp": "esma_update_timestamp",
    }
    _CATEGORY_NAMES: ClassVar[dict[str, str]] = {
        "ifi": "investment_firms",
        "ifu": "investment_funds",
        "oth": "other_financial_institutions",
        "com": "commercial undertakings",
        "ope": "operators_with_commercial_obligations",
    }
    _DIRECTION_NAMES: ClassVar[dict[str, str]] = {"lo": "long", "sh": "short"}
    _MEASURE_NAMES: ClassVar[dict[int, str]] = {
        0: "number_of_positions",
        1: "number_of_positions",
        2: "number_of_positions",
        3: "change_since_previous_report",
        4: "change_since_previous_report",
        5: "change_since_previous_report",
        6: "percentage_of_total_open_interest",
        7: "percentage_of_total_open_interest",
        8: "percentage_of_total_open_interest",
        9: "number_of_persons_holding_positions",
    }
    _RISK_NAMES: ClassVar[dict[int, str]] = {
        0: "risk_reducing",
        1: "other",
        2: "total",
        3: "risk_reducing",
        4: "other",
        5: "total",
        6: "risk_reducing",
        7: "other",
        8: "total",
    }
    DEFAULT_COLUMN_MAPPING: ClassVar[dict[str, str]] = {
        "tv_mic": "trading_venue_mic",
        "time_lastUpdate": "last_update_timestamp",
        "type_s": "record_type",
        "_root_": "root_record_id",
        "tv_name": "trading_venue",
        "_version_": "record_version",
        "wp_pubdt_0": "publication_datetime",
        "wp_refdt_0": "report_date",
        "wp_sts_0": "report_status",
        "wp_cednm_0": "contract_name",
        "wp_rptype": "report_type",
        "wp_rptype_0": "report_type",
    }
    TIME_COLUMNS: ClassVar[tuple[str, ...]] = (
        "report_date",
        "publication_datetime",
        "esma_update_timestamp",
        "last_update_timestamp",
        "timestamp",
    )
    METADATA_COLUMNS: ClassVar[tuple[str, ...]] = (
        "trading_venue",
        "trading_venue_mic",
        "venue_product_code",
        "contract_name",
        "position_quantity_unit",
        "report_status",
        "record_type",
        "root_record_id",
        "record_version",
        "id",
        "entity_type",
        "report_type",
    )
    _FIELD_EXPLANATIONS: ClassVar[dict[str, tuple[str, str, str]]] = {
        "report_date": (
            "Date to which the weekly position report refers.",
            "ESMA Weekly Position Data Reporting Instructions",
            REPORTING_INSTRUCTIONS_URL,
        ),
        "publication_datetime": (
            "Date and time at which the weekly report was published.",
            "ESMA Weekly Position Data Reporting Instructions",
            REPORTING_INSTRUCTIONS_URL,
        ),
        "esma_update_timestamp": (
            "Timestamp when the record was last updated in ESMA's publication system.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "trading_venue": (
            "Name of the trading venue submitting the report.",
            "Commission Implementing Regulation (EU) 2017/1093, Annex I",
            IMPLEMENTING_REGULATION_URL,
        ),
        "trading_venue_mic": (
            "Market Identifier Code (MIC) of the trading venue.",
            "Commission Implementing Regulation (EU) 2017/1093, Annex I",
            IMPLEMENTING_REGULATION_URL,
        ),
        "venue_product_code": (
            "Code assigned by the trading venue to the commodity derivative or emission allowance derivative.",
            "Commission Implementing Regulation (EU) 2017/1093, Annex I",
            IMPLEMENTING_REGULATION_URL,
        ),
        "contract_name": (
            "Name of the commodity derivative, emission allowance, or related derivative.",
            "Commission Implementing Regulation (EU) 2017/1093, Annex I",
            IMPLEMENTING_REGULATION_URL,
        ),
        "position_quantity_unit": (
            "Unit in which the reported position quantity is expressed.",
            "ESMA Weekly Position Data Reporting Instructions",
            REPORTING_INSTRUCTIONS_URL,
        ),
        "report_status": (
            "Status of the submitted weekly report.",
            "ESMA Weekly Position Data Reporting Instructions",
            REPORTING_INSTRUCTIONS_URL,
        ),
        "record_type": (
            "Type of record returned by the ESMA publication register.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "root_record_id": (
            "Internal root identifier for the publication-register record.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "record_version": (
            "Internal version identifier for the publication-register record.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "id": (
            "Internal identifier assigned to the publication-register record.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "entity_type": (
            "Entity type recorded by the publication register.",
            "ESMA publication register field",
            "https://registers.esma.europa.eu/publication/searchRegister",
        ),
        "report_type": (
            "Type of weekly position report, such as the combined report.",
            "ESMA Weekly Position Data Reporting Instructions",
            REPORTING_INSTRUCTIONS_URL,
        ),
    }

    def __init__(
        self,
        *,
        session: Session | None = None,
        timeout: float = 30.0,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if page_size <= 0:
            raise ValueError("page_size must be greater than zero")
        self.session = session or requests.Session()
        self.timeout = timeout
        self.page_size = page_size

    def fetch_reports(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> pd.DataFrame:
        """Return all reports whose weekly report date is in the inclusive range.

        ``start_date`` and ``end_date`` accept ``date``, ``datetime``, or an
        ISO-8601 date string.  ESMA's reports are weekly; the implementation
        requests every Friday in the range and therefore also handles holidays
        and weeks with no publication.
        """
        start = self._coerce_date(start_date)
        end = self._coerce_date(end_date)
        if start > end:
            raise ValueError("start_date must not be after end_date")

        frames = [
            frame
            for report_day in self._fridays_between(start, end)
            for frame in [self._fetch_report_day(report_day)]
            if not frame.empty
        ]
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True, sort=False)

    def get_historic_reports(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> pd.DataFrame:
        """Compatibility alias for :meth:`fetch_reports`."""
        return self.fetch_reports(start_date, end_date)

    def main(
        self,
        start_date: date | datetime | str,
        end_date: date | datetime | str,
    ) -> pd.DataFrame:
        """Fetch reports for use as a simple script-style entry point."""
        return self.fetch_reports(start_date, end_date)

    @classmethod
    def rename_columns(
        cls,
        frame: pd.DataFrame,
        mapping: dict[str, str] | None = None,
    ) -> pd.DataFrame:
        """Return a copy with ESMA technical column names made readable.

        ``mapping`` can override or extend :attr:`DEFAULT_COLUMN_MAPPING`.
        Columns not present in the input, including fields omitted by
        ``fetch_reports``, are ignored.
        """
        column_mapping = dict(cls.DEFAULT_COLUMN_MAPPING)
        if mapping is not None:
            column_mapping.update(mapping)
        renamed = frame.rename(columns=column_mapping).copy()
        ordered = [
            column
            for column in (*cls.TIME_COLUMNS, *cls.METADATA_COLUMNS)
            if column in renamed.columns
        ]
        ordered.extend(column for column in renamed.columns if column not in ordered)
        return renamed.loc[:, ordered]

    @classmethod
    def field_documentation(
        cls,
        fields: pd.DataFrame | list[str] | tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        """Return definitions and official sources for wrapper fields.

        ``fields`` may be a DataFrame or a sequence of column names.  When it
        is omitted, the method returns all documented static fields and the
        position-field naming patterns used by the wrapper.
        """
        known = dict(cls._FIELD_EXPLANATIONS)
        known.update(
            {
                "number_of_positions_*": (
                    "Number of positions held, split by trader category, risk type, and long or short direction.",
                    "ESMA Weekly Position Data Reporting Instructions",
                    cls.REPORTING_INSTRUCTIONS_URL,
                ),
                "change_since_previous_report_*": (
                    "Change in the reported position since the previous weekly report.",
                    "ESMA Weekly Position Data Reporting Instructions",
                    cls.REPORTING_INSTRUCTIONS_URL,
                ),
                "percentage_of_total_open_interest_*": (
                    "Percentage of total open interest represented by the category.",
                    "Commission Implementing Regulation (EU) 2017/1093, Annex I",
                    cls.IMPLEMENTING_REGULATION_URL,
                ),
                "number_of_persons_holding_positions_*": (
                    "Number of persons holding a position in the trader category.",
                    "Commission Implementing Regulation (EU) 2017/1093, Annex I",
                    cls.IMPLEMENTING_REGULATION_URL,
                ),
            }
        )
        if fields is not None:
            requested = (
                list(fields.columns)
                if isinstance(fields, pd.DataFrame)
                else list(fields)
            )
            rows = []
            for field in requested:
                details = known.get(field)
                if details is None:
                    details = next(
                        (
                            value
                            for pattern, value in known.items()
                            if pattern.endswith("*") and field.startswith(pattern[:-1])
                        ),
                        (
                            "Field returned by ESMA but not assigned a specific wrapper definition.",
                            "ESMA publication register",
                            "https://registers.esma.europa.eu/publication/searchRegister",
                        ),
                    )
                rows.append((field, *details))
        else:
            rows = [(field, *details) for field, details in known.items()]
        return pd.DataFrame(
            rows,
            columns=["field", "explanation", "source_document", "source_url"],
        )

    def _fetch_report_day(self, report_day: date) -> pd.DataFrame:
        frames = []
        for start in range(0, 10**9, self.page_size):
            payload = {
                "core": self.REGISTER,
                "pagingSize": str(self.page_size),
                "start": start,
                "keyword": "",
                "sortField": "wp_vpcode asc",
                "criteria": [
                    {
                        "name": "wp_refdt_parametric_date",
                        "value": report_day.isoformat(),
                        "type": "parametricQuery",
                        "isParent": True,
                    }
                ],
                "wt": "csv",
            }
            response = self.session.post(
                self.SEARCH_URL, json=payload, timeout=self.timeout
            )
            response.raise_for_status()
            frame = self._parse_csv(response.text)
            if frame.empty:
                break
            frames.append(frame)
            if len(frame) < self.page_size:
                break
        return (
            pd.concat(frames, ignore_index=True, sort=False)
            if frames
            else pd.DataFrame()
        )

    @classmethod
    def _parse_csv(cls, text: str) -> pd.DataFrame:
        if not text.strip():
            return pd.DataFrame()
        frame = pd.read_csv(StringIO(text), dtype="string")
        frame.columns = frame.columns.str.strip()
        if frame.empty:
            return frame

        frame = frame.rename(columns=cls._STATIC_COLUMNS)
        packed_columns = [
            column
            for column in frame.columns
            if column.startswith("wp_") and column not in {"wp_pos_name", "wp_pos_cat"}
        ]
        for column in packed_columns:
            values = (
                frame[column]
                .fillna("")
                .map(lambda value: [part.strip() for part in str(value).split(",")])
            )
            expanded = values.apply(pd.Series).add_prefix(f"{column}_")
            frame = frame.drop(columns=column).join(expanded)

        frame = frame.drop(columns=["wp_pos_name", "wp_pos_cat"], errors="ignore")
        frame = frame.drop(columns=["time_lastUpdate"], errors="ignore")
        frame = cls._rename_position_columns(frame)
        for column in (
            "report_date",
            "publication_datetime",
            "esma_update_timestamp",
        ):
            if column in frame:
                frame[column] = pd.to_datetime(frame[column], errors="coerce", utc=True)
        return frame.reset_index(drop=True)

    @classmethod
    def _rename_position_columns(cls, frame: pd.DataFrame) -> pd.DataFrame:
        renamed: dict[str, str] = {}
        for column in frame.columns:
            parts = column.split("_")
            if len(parts) < 4 or parts[0] != "wp":
                continue
            category, direction, index_text = parts[1], parts[2], parts[3]
            if not index_text.isdigit():
                continue
            index = int(index_text)
            measure = cls._MEASURE_NAMES.get(index)
            if measure is None:
                continue
            risk = cls._RISK_NAMES.get(index)
            category_name = cls._CATEGORY_NAMES.get(category, category)
            direction_name = cls._DIRECTION_NAMES.get(direction, direction)
            suffix = f"{measure}_{category_name}"
            if risk:
                suffix += f"_{risk}"
            if measure != "number_of_persons_holding_positions":
                suffix += f"_{direction_name}"
            renamed[column] = suffix
        return frame.rename(columns=renamed)

    @staticmethod
    def _coerce_date(value: date | datetime | str) -> date:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "dates must be date, datetime, or ISO-8601 strings"
            ) from exc

    @staticmethod
    def _fridays_between(start: date, end: date) -> Iterator[date]:
        day = start + timedelta(days=(4 - start.weekday()) % 7)
        while day <= end:
            yield day
            day += timedelta(days=7)


__all__ = ["EsmaWeeklyHoldings"]
