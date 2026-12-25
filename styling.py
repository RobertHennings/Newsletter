"""Everything visual: reportlab table styles + builders, plotly chart styling, page layout."""

import base64
import html as html_lib
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Image, KeepTogether, Paragraph, Spacer, Table, TableStyle

import config as cfg
from util import logger, truncate

NAVY = colors.HexColor(cfg.NAVY)
BRAND = colors.HexColor(cfg.BRAND_COLOR)
GREY_DARK = colors.HexColor(cfg.GREY_DARK)
GREY_LIGHT = colors.HexColor(cfg.GREY_LIGHT)
GRID = colors.HexColor(cfg.GRID_COLOR)
HEADER_TEXT = colors.HexColor(cfg.THEME["header_text"])
PAPER = colors.HexColor(cfg.THEME["paper"])
MUTED = colors.HexColor(cfg.THEME["neutral"])


def _rgba(hex_color: str, alpha: float) -> str:
    """Convert '#rrggbb' to a plotly 'rgba(r,g,b,a)' string (used for shaded ranges).

        Args:
            hex_color (str): Value used to control or describe hex color for this operation.
            alpha (float): Value used to control or describe alpha for this operation.

        Returns:
            str: Text result described above.
    """
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{alpha})"


PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 0.75 * inch
CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN
COVER_BAND_HEIGHT = 4.2 * inch

# ----------------------------------------------------------------------------
# Paragraph styles
# ----------------------------------------------------------------------------
_base = getSampleStyleSheet()
STYLES = {
    "h2": ParagraphStyle(
        "h2",
        parent=_base["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        textColor=NAVY,
        spaceBefore=0,
        spaceAfter=2,
        leading=17,
    ),
    "sub": ParagraphStyle("sub", parent=_base["BodyText"], fontSize=8.5, textColor=GREY_DARK, leading=11),
    "body": ParagraphStyle("body", parent=_base["BodyText"], fontName="Helvetica", fontSize=9, leading=12.5),
    "bullet": ParagraphStyle(
        "bullet", parent=_base["BodyText"], fontSize=9, leading=12.5, leftIndent=10, bulletIndent=0, spaceAfter=2
    ),
    "cell": ParagraphStyle("cell", parent=_base["BodyText"], fontName="Helvetica", fontSize=7.5, leading=9),
    "cell_header": ParagraphStyle(
        "cell_header", parent=_base["BodyText"], fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=HEADER_TEXT
    ),
    "note": ParagraphStyle(
        "note",
        parent=_base["BodyText"],
        fontSize=7,
        textColor=colors.HexColor(cfg.THEME["neutral"]),
        leading=9,
        spaceBefore=2,
        spaceAfter=10,
    ),
    "kpi_label": ParagraphStyle(
        "kpi_label", fontName="Helvetica", fontSize=7.5, textColor=GREY_DARK, alignment=TA_CENTER, leading=9
    ),
    "kpi_value": ParagraphStyle(
        "kpi_value",
        fontName="Helvetica-Bold",
        fontSize=17,
        textColor=NAVY,
        alignment=TA_CENTER,
        leading=22,
        spaceBefore=2,
        spaceAfter=2,
    ),
    "toc": ParagraphStyle("toc", parent=_base["BodyText"], fontSize=8, leading=9.5, textColor=NAVY, spaceAfter=0),
    "meta": ParagraphStyle("meta", parent=_base["BodyText"], fontSize=9, textColor=GREY_DARK, leading=13),
}


# ----------------------------------------------------------------------------
# HTML twin (e-mail body). Every helper below that returns a reportlab flowable also attaches an
# `_html` string to it; flowables_to_html() later turns a section into e-mail-safe HTML.
# ----------------------------------------------------------------------------
BODY_PX = cfg.EMAIL_BODY_WIDTH_PX
_FONT = "Arial, Helvetica, sans-serif"
IMG_TOKEN = "@@IMG:%s@@"  # placeholder for chart images, resolved by embed_images()


def _attach(flowable: Any, html: Any) -> Any:
    """Store the HTML rendering (a string, or a function of the row cap for tables) on the flowable and return it.

        Args:
            flowable (Any): Value used to control or describe flowable for this operation.
            html (Any): Value used to control or describe html for this operation.

        Returns:
            Any: Any: Result described above.
    """
    flowable._html = html
    return flowable


def _rl_to_html(text: str) -> str:
    """Convert reportlab mini-markup (font colour, links with colour attribute) to e-mail HTML.

        Args:
            text (str): Value used to control or describe text for this operation.

        Returns:
            str: Text result described above.
    """
    text = re.sub(r'<font color="([^"]+)">', r'<span style="color:\1">', text).replace("</font>", "</span>")
    return re.sub(r'<a href="([^"]*)" color="([^"]+)">', r'<a href="\1" style="color:\2;text-decoration:none">', text)


def _px(points: float) -> int:
    """Points to CSS pixels.

        Args:
            points (float): Value used to control or describe points for this operation.

        Returns:
            int: Integer result described above.
    """
    return max(1, round(points * 4 / 3))


def _numeric_columns(df: pd.DataFrame, skip: Sequence[str] = ()) -> List[int]:
    """Indices of columns (besides the first) whose values are mostly numeric, i.e. right-aligned.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            skip (Sequence[str], optional): Value used to control or describe skip for this operation. Defaults to ().

        Returns:
            List[int]: List of output flowables or records described above.
    """
    out: List[int] = []
    for i, col in enumerate(df.columns):
        if i == 0 or col in skip or df.empty:
            continue
        values = [_fmt(v) for v in df[col] if _fmt(v)]
        if values and sum(bool(_NUMERIC.match(v)) for v in values) / len(values) >= 0.8:
            out.append(i)
    return out


HTML_CSS = f"""
.t{{border-collapse:collapse;font-family:{_FONT};color:{cfg.THEME["text"]};width:100%}}
.t td{{font-size:12px;padding:4px 6px;border-bottom:1px solid {cfg.THEME["grid"]};vertical-align:top}}
.t th{{font-size:12px;padding:5px 6px;color:{cfg.THEME["header_text"]};font-weight:bold;background:{cfg.NAVY}}}
.t.s td,.t.s th{{font-size:11px;padding:3px 6px}}
.z td{{background:{cfg.THEME["zebra"]}}} .h td{{background:{cfg.THEME["highlight"]}}} .m td{{color:{cfg.THEME["neutral"]};font-size:11px}}
.b td{{background:{cfg.NAVY};color:{cfg.THEME["header_text"]};font-weight:bold;padding:5px 6px}}
.u{{background:{cfg.POSITIVE_COLOR};color:{cfg.POSITIVE_TEXT}}} .d{{background:{cfg.NEGATIVE_COLOR};color:{cfg.NEGATIVE_TEXT}}}
a{{color:{cfg.BRAND_COLOR};text-decoration:none}}
    """


def _html_table(
    df: pd.DataFrame,
    conf: Dict[str, Any],
    col_widths: Optional[Sequence[float]],
    wrap_cols: Sequence[str],
    html_cols: Sequence[str],
    highlight_rows: Sequence[int],
    max_rows: Optional[int] = None,
) -> str:
    """DataFrame -> compact e-mail HTML table (CSS classes from HTML_CSS) mirroring build_table.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            conf (Dict[str, Any]): Value used to control or describe conf for this operation.
            col_widths (Optional[Sequence[float]]): Value used to control or describe col widths for this operation.
            wrap_cols (Sequence[str]): Value used to control or describe wrap cols for this operation.
            html_cols (Sequence[str]): Value used to control or describe html cols for this operation.
            highlight_rows (Sequence[int]): Value used to control or describe highlight rows for this operation.
            max_rows (Optional[int], optional): Value used to control or describe max rows for this operation. Defaults to None.

        Returns:
            str: Text result described above.
    """
    numeric = set(_numeric_columns(df, list(wrap_cols) + list(html_cols)))
    total = float(sum(col_widths)) if col_widths else 0.0
    shown = df.head(max_rows or cfg.HTML_MAX_TABLE_ROWS)
    bg = f' style="background:{conf["header_bg"]}"' if conf["header_bg"] != cfg.NAVY else ""
    head = "".join(
        f'<th align="{"right" if i in numeric else "left"}"{bg}'
        + (f' width="{col_widths[i] / total * 100:.0f}%"' if total else "")
        + f">{_escape(str(c))}</th>"
        for i, c in enumerate(df.columns)
    )
    rows = []
    for r, (_, row) in enumerate(shown.iterrows()):
        cls = "h" if r in highlight_rows else ("z" if r % 2 else "")
        cells = "".join(
            f'<td align="{"right" if i in numeric else "left"}">{_rl_to_html(_fmt(v)) if col in html_cols else _escape(_fmt(v))}</td>'
            for i, (col, v) in enumerate(row.items())
        )
        rows.append(f'<tr class="{cls}">{cells}</tr>')
    if len(df) > len(shown):
        rows.append(
            f'<tr class="m"><td colspan="{len(df.columns)}">{len(df) - len(shown)} more rows in the attached PDF.</td></tr>'
        )
    size = " s" if conf["body_font"] < 8 else ""
    return f'<table role="presentation" class="t{size}" width="100%" cellspacing="0" cellpadding="0" border="0"><tr>{head}</tr>{"".join(rows)}</table>'


def heading(text: str, subtitle: str = "") -> Table:
    """Section heading: navy title, optional grey subtitle, accent rule underneath.

        Args:
            text (str): Value used to control or describe text for this operation.
            subtitle (str, optional): Value used to control or describe subtitle for this operation. Defaults to ''.

        Returns:
            Table: Table: Result described above.
    """
    cells: List[Any] = [Paragraph(text, STYLES["h2"])]
    if subtitle:
        cells.append(Paragraph(subtitle, STYLES["sub"]))
    table = Table([[cells]], colWidths=[CONTENT_WIDTH])
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 1.6, BRAND),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    table.keepWithNext = True
    sub = f'<div style="font-size:12px;color:{cfg.GREY_DARK};padding-top:2px">{subtitle}</div>' if subtitle else ""
    return _attach(
        table,
        f'<div style="font-family:{_FONT};padding:10px 0 6px;border-bottom:2px solid {cfg.BRAND_COLOR};'
        f'margin-bottom:10px"><div style="font-size:20px;font-weight:bold;color:{cfg.NAVY}">{text}</div>{sub}</div>',
    )


def note(text: str) -> Paragraph:
    """Small grey text: data sources, footnotes, 'no data' messages.

        Args:
            text (str): Value used to control or describe text for this operation.

        Returns:
            Paragraph: Paragraph: Result described above.
    """
    return _attach(
        Paragraph(text, STYLES["note"]),
        f'<div style="font-family:{_FONT};font-size:11px;line-height:15px;color:{cfg.THEME["neutral"]};margin:4px 0 16px">{_rl_to_html(text)}</div>',
    )


def source_note(text: str) -> Paragraph:
    """Standard 'Source: ...' footnote under a table or chart.

        Args:
            text (str): Value used to control or describe text for this operation.

        Returns:
            Paragraph: Paragraph: Result described above.
    """
    return note(f"Source: {text}")


def bullets(lines: Sequence[str]) -> List[Paragraph]:
    """Bullet list of (mini-HTML) strings.

        Args:
            lines (Sequence[str]): Value used to control or describe lines for this operation.

        Returns:
            List[Paragraph]: List of output flowables or records described above.
    """
    return [
        _attach(
            Paragraph(line, STYLES["bullet"], bulletText="•"),
            f'<div style="font-family:{_FONT};font-size:14px;line-height:20px;padding:0 0 4px 16px;text-indent:-12px">'
            f"&bull;&nbsp; {_rl_to_html(line)}</div>",
        )
        for line in lines
    ]


# ----------------------------------------------------------------------------
# Table styles
# ----------------------------------------------------------------------------
def make_table_style(
    header_bg: colors.Color = NAVY,
    header_font: float = 8,
    body_font: float = 7.5,
    body_align: str = "LEFT",
    padding: float = 3,
    zebra: bool = True,
) -> TableStyle:
    """Clean table: navy header, hairline row separators, light zebra rows, no vertical grid.

        Args:
            header_bg (colors.Color, optional): Value used to control or describe header bg for this operation. Defaults to NAVY.
            header_font (float, optional): Value used to control or describe header font for this operation. Defaults to 8.
            body_font (float, optional): Value used to control or describe body font for this operation. Defaults to 7.5.
            body_align (str, optional): Value used to control or describe body align for this operation. Defaults to 'LEFT'.
            padding (float, optional): Value used to control or describe padding for this operation. Defaults to 3.
            zebra (bool, optional): Value used to control or describe zebra for this operation. Defaults to True.

        Returns:
            TableStyle: TableStyle: Result described above.
    """
    cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), header_bg),
        ("TEXTCOLOR", (0, 0), (-1, 0), HEADER_TEXT),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), header_font),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), body_font),
        ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor(cfg.THEME["text"])),
        ("ALIGN", (0, 0), (-1, -1), body_align),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, GRID),
        ("LINEBELOW", (0, -1), (-1, -1), 0.8, NAVY),
    ]
    if zebra:
        cmds.append(("ROWBACKGROUNDS", (0, 1), (-1, -1), [PAPER, GREY_LIGHT]))
    style = TableStyle(cmds)
    style._html_conf = {"header_bg": "#" + header_bg.hexval()[2:], "body_font": body_font, "padding": padding}
    return style


table_style_econ_releases = make_table_style(body_font=7, padding=2.5)
table_style_eurex_events = make_table_style(header_font=9, body_font=8.5, padding=3.5)
table_style_news_releases = make_table_style(header_font=8.5, body_font=7.5)
table_style_performance = make_table_style(header_bg=BRAND)

_NUMERIC = re.compile(r"^[+\-−]?[\d.,]+\s*(%|bn|bp)?$")


def _fmt(value: Any) -> str:
    """Cell text: blanks for NaN/None, thousands separators for floats.

        Args:
            value (Any): Value used to control or describe value for this operation.

        Returns:
            str: Text result described above.
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, float):
        return f"{value:,.2f}"
    return str(value)


def _escape(text: str) -> str:
    """Escape characters that reportlab's mini-HTML would misread.

        Args:
            text (str): Value used to control or describe text for this operation.

        Returns:
            str: Text result described above.
    """
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_table(
    df: pd.DataFrame,
    style: TableStyle = table_style_econ_releases,
    col_widths: Optional[Sequence[float]] = None,
    wrap_cols: Sequence[str] = (),
    html_cols: Sequence[str] = (),
    highlight_rows: Sequence[int] = (),
) -> Table:
    """DataFrame -> Table.

        wrap_cols: wrapping text (escaped). html_cols: wrapping text that already contains markup.
        highlight_rows: 0-based data-row positions to tint (e.g. energy-relevant releases).
        Numeric columns are right-aligned automatically.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            style (TableStyle, optional): Value used to control or describe style for this operation. Defaults to table_style_econ_releases.
            col_widths (Optional[Sequence[float]], optional): Value used to control or describe col widths for this operation. Defaults to None.
            wrap_cols (Sequence[str], optional): Value used to control or describe wrap cols for this operation. Defaults to ().
            html_cols (Sequence[str], optional): Value used to control or describe html cols for this operation. Defaults to ().
            highlight_rows (Sequence[int], optional): Value used to control or describe highlight rows for this operation. Defaults to ().

        Returns:
            Table: Table: Result described above.
    """
    numeric_idx = set(_numeric_columns(df, list(wrap_cols) + list(html_cols)))
    header_cells = [
        Paragraph(
            _escape(str(col)),
            ParagraphStyle(
                f"cell_header_{i}",
                parent=STYLES["cell_header"],
                alignment=2 if i in numeric_idx else 0,
            ),
        )
        for i, col in enumerate(df.columns)
    ]
    rows: List[List[Any]] = [header_cells]
    for _, row in df.iterrows():
        rows.append(
            [
                (
                    Paragraph(_fmt(v) if col in html_cols else _escape(_fmt(v)), STYLES["cell"])
                    if (col in wrap_cols or col in html_cols)
                    else _fmt(v)
                )
                for col, v in row.items()
            ]
        )
    table = Table(rows, colWidths=col_widths, repeatRows=1)
    table.setStyle(style)
    for i in _numeric_columns(df, list(wrap_cols) + list(html_cols)):
        table.setStyle(TableStyle([("ALIGN", (i, 0), (i, -1), "RIGHT")]))
    for r in highlight_rows:
        table.setStyle(TableStyle([("BACKGROUND", (0, r + 1), (-1, r + 1), colors.HexColor(cfg.THEME["highlight"]))]))
    conf = getattr(style, "_html_conf", {"header_bg": cfg.NAVY, "body_font": 7.5, "padding": 3})
    return _attach(
        table, lambda rows=None: _html_table(df, conf, col_widths, wrap_cols, html_cols, highlight_rows, rows)
    )


def build_news_table(news: pd.DataFrame) -> Table:
    """Date | optional topic | source | clickable, wrapping headline.

        Args:
            news (pd.DataFrame): Value used to control or describe news for this operation.

        Returns:
            Table: Table: Result described above.
    """
    rows = news.assign(
        Date=news["Published"].dt.strftime("%d.%m. %H:%M"),
        Headline=[
            f'<a href="{_escape(link)}" color="{cfg.BRAND_COLOR}">{_escape(truncate(title, cfg.NEWS_TITLE_MAX_CHARS))}</a>'
            for title, link in zip(news["Title"], news["Link"])
        ],
    )
    if "Topic" in news.columns:
        rows = rows[["Date", "Topic", "Source", "Headline"]]
        widths = [0.85 * inch, 1.15 * inch, 1.0 * inch, CONTENT_WIDTH - 3.0 * inch]
    else:
        rows = rows[["Date", "Source", "Headline"]]
        widths = [0.95 * inch, 1.25 * inch, CONTENT_WIDTH - 2.2 * inch]
    return build_table(
        rows,
        table_style_news_releases,
        col_widths=widths,
        html_cols=["Headline"],
    )


def _html_performance(sections: Dict[str, pd.DataFrame], decimals: int) -> str:
    """HTML twin of build_performance_table: one navy header per block, green / red change cells.

        Args:
            sections (Dict[str, pd.DataFrame]): Named data sections to combine into the output.
            decimals (int): Value used to control or describe decimals for this operation.

        Returns:
            str: Text result described above.
    """
    out = ['<table role="presentation" class="t s" width="100%" cellspacing="0" cellpadding="0" border="0">']
    heads = ["Ticker", "Price", "1D %", "7D %", "30D %", "YtD %"]
    for title, perf in sections.items():
        out.append(
            f'<tr class="b"><td>{_escape(title)}</td>' + "".join(f'<td align="right">{h}</td>' for h in heads) + "</tr>"
        )
        for name, r in perf.iterrows():
            cells = [
                f"<td>{_escape(str(name).rstrip('_'))}</td>",
                f'<td align="right">{_escape(str(r["Ticker"]))}</td>',
                f'<td align="right">{r["Price"]:,.{decimals}f}</td>' if pd.notna(r["Price"]) else "<td></td>",
            ]
            for c in perf.columns[2:]:
                cells.append(
                    "<td></td>"
                    if pd.isna(r[c])
                    else f'<td align="right" class="{"u" if r[c] >= 0 else "d"}">{r[c]:+.{decimals}f}</td>'
                )
            out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table>")
    return "".join(out)


def build_performance_table(sections: Dict[str, pd.DataFrame], decimals: int = cfg.PERFORMANCE_ROUND) -> Table:
    """Stacked performance blocks with a navy header row per block; changes are green/red.

        Args:
            sections (Dict[str, pd.DataFrame]): Named data sections to combine into the output.
            decimals (int, optional): Value used to control or describe decimals for this operation. Defaults to cfg.PERFORMANCE_ROUND.

        Returns:
            Table: Table: Result described above.
    """
    headers = ["Ticker", "Price", "1D %", "7D %", "30D %", "YtD %"]
    rows: List[List[str]] = []
    header_rows: List[int] = []
    cell_cmds: List[Tuple] = []
    for title, perf in sections.items():
        header_rows.append(len(rows))
        rows.append([title] + headers)
        for name, r in perf.iterrows():
            rows.append(
                [str(name).rstrip("_"), r["Ticker"], f"{r['Price']:,.{decimals}f}" if pd.notna(r["Price"]) else ""]
                + [f"{r[c]:+.{decimals}f}" if pd.notna(r[c]) else "" for c in perf.columns[2:]]
            )
            for col, c in enumerate(perf.columns[2:], start=3):
                if pd.notna(r[c]):
                    up = r[c] >= 0
                    pos = (col, len(rows) - 1)
                    cell_cmds += [
                        ("BACKGROUND", pos, pos, colors.HexColor(cfg.POSITIVE_COLOR if up else cfg.NEGATIVE_COLOR)),
                        ("TEXTCOLOR", pos, pos, colors.HexColor(cfg.POSITIVE_TEXT if up else cfg.NEGATIVE_TEXT)),
                    ]
    style = TableStyle(
        [
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
            ("LINEBELOW", (0, 0), (-1, -1), 0.25, GRID),
        ]
        + [
            c
            for r in header_rows
            for c in (
                ("BACKGROUND", (0, r), (-1, r), NAVY),
                ("TEXTCOLOR", (0, r), (-1, r), HEADER_TEXT),
                ("FONTNAME", (0, r), (-1, r), "Helvetica-Bold"),
                ("TOPPADDING", (0, r), (-1, r), 4),
                ("BOTTOMPADDING", (0, r), (-1, r), 4),
            )
        ]
        + cell_cmds
    )
    table = Table(rows, colWidths=[2.1 * inch, 0.85 * inch, 0.85 * inch] + [0.74 * inch] * 4)
    table.setStyle(style)
    return _attach(table, _html_performance(sections, decimals))


def kpi_tiles(tiles: Sequence[Dict[str, Any]]) -> Table:
    """Row of headline tiles. Each tile: label, value (str), change (float %, optional), caption.

        Args:
            tiles (Sequence[Dict[str, Any]]): Value used to control or describe tiles for this operation.

        Returns:
            Table: Table: Result described above.
    """
    cells = []
    for t in tiles:
        chg = t.get("change")
        up = chg is not None and chg >= 0
        chg_color = cfg.POSITIVE_TEXT if up else cfg.NEGATIVE_TEXT
        chg_txt = (
            ""
            if chg is None or pd.isna(chg)
            else f'<font color="{chg_color}">{chg:+.1f}% {t.get("caption", "")}</font>'
        )
        cells.append(
            [
                Paragraph(t["label"], STYLES["kpi_label"]),
                Paragraph(t["value"], STYLES["kpi_value"]),
                Paragraph(chg_txt, STYLES["kpi_label"]),
            ]
        )
    gap = 6
    width = (CONTENT_WIDTH - gap * (len(cells) - 1)) / len(cells)
    widths: List[float] = []
    row: List[Any] = []
    for i, c in enumerate(cells):
        row.append(c)
        widths.append(width)
        if i < len(cells) - 1:
            row.append("")
            widths.append(gap)
    table = Table([row], colWidths=widths)
    cmds: List[Tuple] = []
    for i in range(0, len(row), 2):
        cmds += [("BACKGROUND", (i, 0), (i, 0), GREY_LIGHT), ("LINEABOVE", (i, 0), (i, 0), 2, BRAND)]
    table.setStyle(
        TableStyle(
            cmds
            + [
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    html_cells = []
    for t in tiles:
        chg = t.get("change")
        chg_txt = (
            "&nbsp;"
            if chg is None or pd.isna(chg)
            else (
                f'<span style="color:{cfg.POSITIVE_TEXT if chg >= 0 else cfg.NEGATIVE_TEXT}">{chg:+.1f}% {t.get("caption", "")}</span>'
            )
        )
        html_cells.append(
            f'<td align="center" valign="middle" width="{100 // len(tiles)}%" style="background:{cfg.GREY_LIGHT};border-top:3px solid {cfg.BRAND_COLOR};'
            f'padding:10px 4px"><div style="font-size:11px;color:{cfg.GREY_DARK};line-height:14px">{t["label"]}</div>'
            f'<div style="font-size:24px;font-weight:bold;color:{cfg.NAVY};padding:3px 0">{t["value"]}</div>'
            f'<div style="font-size:11px">{chg_txt}</div></td>'
        )
    gap = f'<td width="6" style="font-size:1px">&nbsp;</td>'
    return _attach(
        table,
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="font-family:{_FONT};'
        f'margin-bottom:6px"><tr>{gap.join(html_cells)}</tr></table>',
    )


# ----------------------------------------------------------------------------
# Charts (plotly)
# ----------------------------------------------------------------------------
def style_figure(fig: go.Figure, legend_top: bool = True) -> go.Figure:
    """Apply the newsletter look: white, horizontal hairline grid, no frame, Helvetica.

        Args:
            fig (go.Figure): Value used to control or describe fig for this operation.
            legend_top (bool, optional): Value used to control or describe legend top for this operation. Defaults to True.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    fig.update_layout(
        plot_bgcolor=cfg.THEME["paper"],
        paper_bgcolor=cfg.THEME["paper"],
        font=dict(family="Helvetica, Arial, sans-serif", size=12, color=cfg.GREY_DARK),
        margin=dict(l=10, r=20, t=30 if legend_top else 10, b=10, pad=2),
        legend=(
            dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title_text="")
            if legend_top
            else dict()
        ),
        colorway=cfg.DEFAULT_COLOR_SEQUENCE,
    )
    fig.update_xaxes(
        showgrid=False,
        showline=True,
        linecolor=cfg.THEME["axis"],
        ticks="outside",
        tickcolor=cfg.THEME["axis"],
        title_text=None,
    )
    fig.update_yaxes(showgrid=True, gridcolor=cfg.GRID_COLOR, zeroline=False, showline=False, title_font=dict(size=11))
    return fig


def add_end_labels(fig: go.Figure, fmt: str = "{:,.1f}") -> go.Figure:
    """Label the last point of every line (less clutter than labelling every point).

        Args:
            fig (go.Figure): Value used to control or describe fig for this operation.
            fmt (str, optional): Value used to control or describe fmt for this operation. Defaults to '{:,.1f}'.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    for trace in fig.data:
        if trace.y is not None and len(trace.y):
            fig.add_annotation(
                x=trace.x[-1],
                y=trace.y[-1],
                text=fmt.format(trace.y[-1]),
                showarrow=False,
                xanchor="left",
                xshift=6,
                font=dict(size=11, color=trace.line.color),
            )
    return fig


def line_chart(
    df: pd.DataFrame,
    x: str,
    y: str,
    color: str,
    color_map: Optional[Dict[str, str]] = None,
    labels: bool = False,
    markers: bool = False,
    end_labels: bool = True,
    title_y: Optional[str] = None,
) -> go.Figure:
    """Styled multi-series line chart; optional point labels and last-value labels.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            x (str): Value used to control or describe x for this operation.
            y (str): Value used to control or describe y for this operation.
            color (str): Value used to control or describe color for this operation.
            color_map (Optional[Dict[str, str]], optional): Value used to control or describe color map for this operation. Defaults to None.
            labels (bool, optional): Value used to control or describe labels for this operation. Defaults to False.
            markers (bool, optional): Value used to control or describe markers for this operation. Defaults to False.
            end_labels (bool, optional): Value used to control or describe end labels for this operation. Defaults to True.
            title_y (Optional[str], optional): Value used to control or describe title y for this operation. Defaults to None.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    fig = px.line(
        df,
        x=x,
        y=y,
        color=color,
        markers=markers,
        text=y if labels else None,
        color_discrete_map=color_map,
        color_discrete_sequence=cfg.DEFAULT_COLOR_SEQUENCE,
    )
    fig.update_traces(line=dict(width=2.5))
    if labels:
        fig.update_traces(textposition="top center")
    if end_labels:
        add_end_labels(fig)
    fig.update_yaxes(title_text=title_y)
    return style_figure(fig)


def bar_chart(
    df: pd.DataFrame,
    x: str,
    y: str,
    color: str,
    color_map: Optional[Dict[str, str]] = None,
    barmode: str = "group",
    labels: bool = True,
    title_y: Optional[str] = None,
) -> go.Figure:
    """Styled bar chart (grouped or stacked), optionally with value labels.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            x (str): Value used to control or describe x for this operation.
            y (str): Value used to control or describe y for this operation.
            color (str): Value used to control or describe color for this operation.
            color_map (Optional[Dict[str, str]], optional): Value used to control or describe color map for this operation. Defaults to None.
            barmode (str, optional): Value used to control or describe barmode for this operation. Defaults to 'group'.
            labels (bool, optional): Value used to control or describe labels for this operation. Defaults to True.
            title_y (Optional[str], optional): Value used to control or describe title y for this operation. Defaults to None.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    fig = px.bar(
        df,
        x=x,
        y=y,
        color=color,
        text=y if labels else None,
        barmode=barmode,
        color_discrete_map=color_map,
        color_discrete_sequence=cfg.DEFAULT_COLOR_SEQUENCE,
    )
    if labels:
        fig.update_traces(textposition="outside", cliponaxis=False)
    fig.update_yaxes(title_text=title_y)
    return style_figure(fig)


def panel_chart(df: pd.DataFrame, colors_: Optional[Sequence[str]] = None, fmt: str = "{:,.1f}") -> go.Figure:
    """One stacked panel per column of a wide frame (shared x axis), with a zero line and end labels.

        Args:
            df (pd.DataFrame): Input pandas DataFrame to format, summarize, or render.
            colors_ (Optional[Sequence[str]], optional): Value used to control or describe colors  for this operation. Defaults to None.
            fmt (str, optional): Value used to control or describe fmt for this operation. Defaults to '{:,.1f}'.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    from plotly.subplots import make_subplots

    cols = list(df.columns)
    palette = list(colors_ or cfg.DEFAULT_COLOR_SEQUENCE)
    fig = make_subplots(rows=len(cols), cols=1, shared_xaxes=True, vertical_spacing=0.08, subplot_titles=cols)
    for i, col in enumerate(cols, start=1):
        series = df[col].dropna()
        fig.add_trace(
            go.Scatter(
                x=series.index,
                y=series.values,
                mode="lines",
                name=col,
                line=dict(color=palette[(i - 1) % len(palette)], width=2.5),
                showlegend=False,
            ),
            row=i,
            col=1,
        )
        fig.add_annotation(
            x=series.index[-1],
            y=series.values[-1],
            text=fmt.format(series.values[-1]),
            showarrow=False,
            xanchor="left",
            xshift=6,
            font=dict(size=11, color=palette[(i - 1) % len(palette)]),
            row=i,
            col=1,
        )
        fig.add_hline(y=0, line=dict(color=cfg.THEME["axis"], width=1, dash="dot"), row=i, col=1)
    fig.update_annotations(font=dict(size=12, color=cfg.NAVY), xanchor="left")
    for ann in fig.layout.annotations[: len(cols)]:  # subplot titles flush left
        ann.update(x=0, xref="paper")
    style_figure(fig, legend_top=False)
    fig.update_layout(margin=dict(l=10, r=40, t=40, b=10))
    return fig


def band_chart(band: pd.DataFrame, unit: str, current_label: str = "Current year") -> go.Figure:
    """Current year vs the min/max range and average of previous years, by ISO week.

        Args:
            band (pd.DataFrame): Value used to control or describe band for this operation.
            unit (str): Value used to control or describe unit for this operation.
            current_label (str, optional): Value used to control or describe current label for this operation. Defaults to 'Current year'.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(x=band["Week"], y=band["Max"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip")
    )
    fig.add_trace(
        go.Scatter(
            x=band["Week"],
            y=band["Min"],
            mode="lines",
            line=dict(width=0),
            fill="tonexty",
            fillcolor=_rgba(cfg.NAVY, 0.12),
            name="5y range",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=band["Week"],
            y=band["Avg"],
            mode="lines",
            name="5y average",
            line=dict(color=cfg.GREY_DARK, width=1.8, dash="dash"),
        )
    )
    cur = band.dropna(subset=["Current"])
    fig.add_trace(
        go.Scatter(
            x=cur["Week"], y=cur["Current"], mode="lines", name=current_label, line=dict(color=cfg.BRAND_COLOR, width=3)
        )
    )
    fig.add_annotation(
        x=cur["Week"].iloc[-1],
        y=cur["Current"].iloc[-1],
        text=f"{cur['Current'].iloc[-1]:,.1f}",
        showarrow=False,
        xanchor="left",
        xshift=6,
        font=dict(size=11, color=cfg.BRAND_COLOR),
    )
    fig.update_yaxes(title_text=unit)
    fig.update_xaxes(title_text="ISO week", dtick=4)
    return style_figure(fig)


def heatmap_chart(matrix: pd.DataFrame) -> go.Figure:
    """Annotated correlation heatmap (-1 to +1) on a diverging navy / magenta scale.

        Args:
            matrix (pd.DataFrame): Value used to control or describe matrix for this operation.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    fig = px.imshow(
        matrix.round(2),
        text_auto=".2f",
        zmin=-1,
        zmax=1,
        aspect="auto",
        color_continuous_scale=[(0, cfg.NAVY), (0.5, cfg.THEME["paper"]), (1, cfg.BRAND_COLOR)],
    )
    fig.update_coloraxes(showscale=False)
    fig.update_xaxes(
        side="top", showgrid=False, showline=False, ticks="", title_text=None, tickangle=0, tickfont=dict(size=10)
    )
    fig.update_yaxes(showgrid=False, ticks="", title_text=None, automargin=True)
    fig.update_layout(
        plot_bgcolor=cfg.THEME["paper"],
        paper_bgcolor=cfg.THEME["paper"],
        margin=dict(l=10, r=10, t=10, b=10),
        font=dict(family="Helvetica, Arial, sans-serif", size=12, color=cfg.GREY_DARK),
    )
    return fig


def multi_panel_chart(panels: Sequence[Dict[str, Any]], fmt: str = "{:,.1f}") -> go.Figure:
    """Stacked panels sharing the x axis. Each panel: {"title", "df" (wide, index = x), "kind": "line"|"bar", "colors"}.

        Args:
            panels (Sequence[Dict[str, Any]]): Ordered chart panels, each containing a title and plotted data frame.
            fmt (str, optional): Value used to control or describe fmt for this operation. Defaults to '{:,.1f}'.

        Returns:
            go.Figure: go.Figure: Result described above.
    """
    from plotly.subplots import make_subplots

    fig = make_subplots(
        rows=len(panels), cols=1, shared_xaxes=True, vertical_spacing=0.09, subplot_titles=[p["title"] for p in panels]
    )
    palette = list(cfg.DEFAULT_COLOR_SEQUENCE)
    for i, panel in enumerate(panels, start=1):
        for j, col in enumerate(panel["df"].columns):
            s = panel["df"][col].dropna()
            color = (panel.get("colors") or palette)[j % len(panel.get("colors") or palette)]
            if panel.get("kind") == "bar":
                fig.add_trace(
                    go.Bar(
                        x=s.index,
                        y=s.values,
                        name=col,
                        marker_color=[cfg.BRAND_COLOR if v >= 0 else cfg.ORANGE for v in s.values],
                        showlegend=False,
                    ),
                    row=i,
                    col=1,
                )
            else:
                fig.add_trace(
                    go.Scatter(
                        x=s.index,
                        y=s.values,
                        mode="lines",
                        name=col,
                        line=dict(color=color, width=2.3),
                        showlegend=False,
                    ),
                    row=i,
                    col=1,
                )
                fig.add_annotation(
                    x=s.index[-1],
                    y=s.values[-1],
                    text=f"{col}: {fmt.format(s.values[-1])}",
                    showarrow=False,
                    xanchor="right",
                    yshift=12 if j % 2 == 0 else -12,
                    font=dict(size=10, color=color),
                    row=i,
                    col=1,
                )
        fig.add_hline(y=0, line=dict(color=cfg.THEME["axis"], width=1, dash="dot"), row=i, col=1)
    for ann in fig.layout.annotations[: len(panels)]:
        ann.update(x=0, xref="paper", xanchor="left", font=dict(size=12, color=cfg.NAVY))
    style_figure(fig, legend_top=False)
    fig.update_layout(margin=dict(l=10, r=20, t=40, b=10))
    return fig


def session_strip_chart(
    df: pd.DataFrame, now: Optional[pd.Timestamp] = None, origin: Optional[pd.Timestamp] = None
) -> go.Figure:
    """One row per market with horizontal bars for each trading session.

        Args:
            df (pd.DataFrame): Columns Market, Start, End (timestamps), Label (optional session name).
            now (Optional[pd.Timestamp], optional): Reference time; draws a vertical marker when inside the window.
            origin (Optional[pd.Timestamp], optional): Axis origin (defaults to the earliest session day).

        Returns:
            go.Figure: Broken-bar (Gantt-style) session strip in the house style.
    """
    work = df.copy()
    work["Start"] = pd.to_datetime(work["Start"])
    work["End"] = pd.to_datetime(work["End"])
    work = work[work["End"] > work["Start"]].sort_values(["Market", "Start"])
    if work.empty:
        return go.Figure()
    origin = pd.Timestamp(origin).normalize() if origin is not None else work["Start"].min().normalize()
    work["StartH"] = (work["Start"] - origin).dt.total_seconds() / 3600.0
    work["EndH"] = (work["End"] - origin).dt.total_seconds() / 3600.0
    work["Hours"] = work["EndH"] - work["StartH"]
    markets = list(work["Market"].drop_duplicates())
    palette = list(cfg.DEFAULT_COLOR_SEQUENCE)
    fig = go.Figure()
    for market in markets:
        rows = work[work["Market"] == market]
        color = palette[markets.index(market) % len(palette)]
        for _, row in rows.iterrows():
            label = str(row["Label"]) if "Label" in work.columns and pd.notna(row["Label"]) else ""
            fig.add_trace(
                go.Bar(
                    x=[float(row["Hours"])],
                    y=[market],
                    base=[float(row["StartH"])],
                    orientation="h",
                    width=0.55,
                    marker=dict(color=color, line=dict(color=color, width=0)),
                    hovertemplate=f"{label}<extra></extra>",
                    showlegend=False,
                )
            )
    if now is not None:
        moment = pd.Timestamp(now)
        moment_h = (moment - origin).total_seconds() / 3600.0
        if 0 <= moment_h <= float(work["EndH"].max()):
            fig.add_vline(
                x=moment_h,
                line=dict(color=cfg.BRAND_COLOR, width=1.5, dash="dash"),
                annotation_text=f"Now {moment:%H:%M}",
                annotation_position="top",
                annotation_font=dict(size=11, color=cfg.BRAND_COLOR),
            )
    style_figure(fig, legend_top=False)
    fig.update_layout(
        barmode="overlay",
        margin=dict(l=10, r=20, t=40, b=10),
        yaxis=dict(categoryorder="array", categoryarray=markets[::-1], showgrid=False, zeroline=False),
        xaxis=dict(
            title_text=None,
            range=[0, float(work["EndH"].max())],
            tickvals=[h for h in range(0, 25, 3)],
            ticktext=[f"{h:02d}:00" for h in range(0, 25, 3)],
        ),
    )
    return fig


def save_figure(fig: go.Figure, filename: str, height: Optional[int] = None) -> Optional[Path]:
    """Export a figure as PNG into the graphs folder. Returns None if export is unavailable.

        Args:
            fig (go.Figure): Value used to control or describe fig for this operation.
            filename (str): Value used to control or describe filename for this operation.
            height (Optional[int], optional): Value used to control or describe height for this operation. Defaults to None.

        Returns:
            Optional[Path]: Optional[Path]: Result described above.
    """
    path = cfg.GRAPH_DIR / filename
    try:
        fig.write_image(str(path), width=cfg.CHART_WIDTH, height=height or cfg.CHART_HEIGHT, scale=cfg.CHART_SCALE)
        return path
    except Exception as exc:  # noqa: BLE001 - usually kaleido/Chrome missing
        logger.warning("Could not export %s: %s", filename, exc)
        return None


def chart_image(path: Optional[Path]) -> Optional[Image]:
    """PNG -> reportlab Image scaled to the content width (aspect ratio kept).

        Args:
            path (Optional[Path]): Filesystem path to the input or output file.

        Returns:
            Optional[Image]: Optional[Image]: Result described above.
    """
    if path is None or not Path(path).exists():
        return None
    img = Image(str(path))
    ratio = img.imageHeight / img.imageWidth
    img = Image(str(path), width=CONTENT_WIDTH, height=CONTENT_WIDTH * ratio)
    return _attach(
        img,
        f'<img src="{IMG_TOKEN % Path(path).resolve()}" width="{BODY_PX}" alt="Chart" '
        f'style="display:block;width:100%;max-width:{BODY_PX}px;height:auto;border:0">',
    )


# ----------------------------------------------------------------------------
# Page layout
# ----------------------------------------------------------------------------
def cover_page(calendar_week: int, year: int, period: str, report_date: str, contents: Sequence[str] = ()) -> List:
    """Flowables below the cover band: meta data and the contents list.

        Args:
            calendar_week (int): Value used to control or describe calendar week for this operation.
            year (int): Value used to control or describe year for this operation.
            period (str): Delivery or aggregation period for the requested futures contract.
            report_date (str): Value used to control or describe report date for this operation.
            contents (Sequence[str], optional): Ordered section titles shown in the report contents list. Defaults to ().

        Returns:
            List: List of output flowables or records described above.
    """
    story: List = [Spacer(1, COVER_BAND_HEIGHT - 0.9 * inch + 0.1 * inch)]
    story.append(
        Paragraph(
            f"Report date: {report_date} &nbsp;|&nbsp; Author: {cfg.REPORT_AUTHOR} "
            f"&nbsp;|&nbsp; {cfg.REPORT_AUTHOR_SUBTITLE}",
            STYLES["meta"],
        )
    )
    if contents:
        story += [Spacer(1, 0.12 * inch), heading("In this issue")]
        items = [
            Paragraph(f'<font color="{cfg.BRAND_COLOR}"><b>{i:02d}</b></font> &nbsp; {c}', STYLES["toc"])
            for i, c in enumerate(contents, start=1)
        ]
        columns = 3 if len(items) > 24 else 2
        chunk_size = (len(items) + columns - 1) // columns
        chunks = [items[i * chunk_size : (i + 1) * chunk_size] for i in range(columns)]
        rows = list(zip(*[chunk + [""] * (chunk_size - len(chunk)) for chunk in chunks]))
        toc = Table(rows, colWidths=[CONTENT_WIDTH / columns] * columns)
        toc.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 1),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )
        story.append(toc)
    return story


def _draw_cover(canvas: Canvas, doc: BaseDocTemplate, cw: str) -> None:
    """Navy cover band with title, week and logo.

        Args:
            canvas (Canvas): Value used to control or describe canvas for this operation.
            doc (BaseDocTemplate): Value used to control or describe doc for this operation.
            cw (str): Value used to control or describe cw for this operation.

        Returns:
            None: None. Performs the documented operation without returning a value.
    """
    canvas.setFillColor(NAVY)
    canvas.rect(0, PAGE_HEIGHT - COVER_BAND_HEIGHT, PAGE_WIDTH, COVER_BAND_HEIGHT, stroke=0, fill=1)
    canvas.setFillColor(BRAND)
    canvas.rect(0, PAGE_HEIGHT - COVER_BAND_HEIGHT - 5, PAGE_WIDTH, 5, stroke=0, fill=1)
    canvas.setFillColor(HEADER_TEXT)
    canvas.setFont("Helvetica", 11)
    canvas.drawString(MARGIN, PAGE_HEIGHT - 1.3 * inch, cfg.COVER_KICKER)
    canvas.setFont("Helvetica-Bold", 30)
    canvas.drawString(MARGIN, PAGE_HEIGHT - 2.2 * inch, cfg.REPORT_TITLE)
    canvas.setFont("Helvetica", 16)
    canvas.drawString(MARGIN, PAGE_HEIGHT - 2.7 * inch, cw)
    if Path(cfg.LOGO_FILE).exists():
        canvas.drawImage(
            str(cfg.LOGO_FILE),
            PAGE_WIDTH - MARGIN - 1.1 * inch,
            PAGE_HEIGHT - 1.4 * inch,
            width=1.1 * inch,
            height=1.1 * inch,
            preserveAspectRatio=True,
            mask="auto",
        )


def make_page_decorators(cw_label: str) -> Tuple[Any, Any]:
    """Return (first_page, later_pages) callbacks bound to the issue label (date / calendar week).

        Args:
            cw_label (str): Value used to control or describe cw label for this operation.

        Returns:
            Tuple[Any, Any]: Tuple of results described above.
    """

    def footer(canvas: Canvas, doc: BaseDocTemplate) -> None:
        """Disclaimer and page number.

            Args:
                canvas (Canvas): Value used to control or describe canvas for this operation.
                doc (BaseDocTemplate): Value used to control or describe doc for this operation.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        canvas.setFont("Helvetica", 6.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, 0.5 * inch, cfg.REPORT_DISCLAIMER)
        canvas.drawRightString(PAGE_WIDTH - MARGIN, 0.5 * inch, f"{doc.page}")

    def first(canvas: Canvas, doc: BaseDocTemplate) -> None:
        """Cover page: band, title and footer.

            Args:
                canvas (Canvas): Value used to control or describe canvas for this operation.
                doc (BaseDocTemplate): Value used to control or describe doc for this operation.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        canvas.saveState()
        _draw_cover(canvas, doc, cw_label)
        footer(canvas, doc)
        canvas.restoreState()

    def later(canvas: Canvas, doc: BaseDocTemplate) -> None:
        """Running header and footer for all following pages.

            Args:
                canvas (Canvas): Value used to control or describe canvas for this operation.
                doc (BaseDocTemplate): Value used to control or describe doc for this operation.

            Returns:
                None: None. Performs the documented operation without returning a value.
        """
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(NAVY)
        canvas.drawString(MARGIN, PAGE_HEIGHT - 0.5 * inch, cfg.REPORT_TITLE.upper())
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(GREY_DARK)
        canvas.drawRightString(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 0.5 * inch, cw_label)
        canvas.setStrokeColor(BRAND)
        canvas.setLineWidth(0.8)
        canvas.line(MARGIN, PAGE_HEIGHT - 0.56 * inch, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 0.56 * inch)
        footer(canvas, doc)
        canvas.restoreState()

    return first, later


# ----------------------------------------------------------------------------
# HTML report assembly (e-mail body)
# ----------------------------------------------------------------------------
def flowables_to_html(flowables: Sequence[Any], max_rows: Optional[int] = None) -> str:
    """Render a list of flowables (as returned by the section builders) to e-mail HTML.

        Flowables without an `_html` twin (page breaks etc.) are ignored; spacers become empty blocks.

        Args:
            flowables (Sequence[Any]): Value used to control or describe flowables for this operation.
            max_rows (Optional[int], optional): Value used to control or describe max rows for this operation. Defaults to None.

        Returns:
            str: Text result described above.
    """
    parts: List[str] = []
    for f in flowables:
        if isinstance(f, KeepTogether):
            parts.append(flowables_to_html(f._content, max_rows))
        elif hasattr(f, "_html"):
            parts.append(f._html(max_rows) if callable(f._html) else f._html)
        elif isinstance(f, Spacer):
            parts.append(
                f'<div style="height:{_px(f.height)}px;line-height:{_px(f.height)}px;font-size:1px">&nbsp;</div>'
            )
    return "\n".join(parts)


def html_report(
    sections: Sequence[Tuple[str, Sequence[Any]]],
    cw_label: str,
    report_date: str,
    preheader: str = "",
    max_rows: Optional[int] = None,
) -> str:
    """Complete e-mail HTML: header band, contents (anchor links), all sections, disclaimer footer.

        Images are still placeholders at this point; run embed_images() on the result.

        Args:
            sections (Sequence[Tuple[str, Sequence[Any]]]): Named data sections to combine into the output.
            cw_label (str): Value used to control or describe cw label for this operation.
            report_date (str): Value used to control or describe report date for this operation.
            preheader (str, optional): Value used to control or describe preheader for this operation. Defaults to ''.
            max_rows (Optional[int], optional): Value used to control or describe max rows for this operation. Defaults to None.

        Returns:
            str: Text result described above.
    """
    toc_items = [
        f'<td valign="top" width="50%" style="padding:3px 0;font-size:14px"><span style="color:{cfg.BRAND_COLOR};font-weight:bold">'
        f'{i:02d}</span>&nbsp; <a href="#sec{i:02d}" style="color:{cfg.NAVY};text-decoration:none">{title}</a></td>'
        for i, (title, _) in enumerate(sections, start=1)
    ]
    half = (len(toc_items) + 1) // 2
    toc_rows = "".join(
        f"<tr>{toc_items[i]}{toc_items[i + half] if i + half < len(toc_items) else '<td></td>'}</tr>"
        for i in range(half)
    )
    body = "".join(
        f'<tr><td style="padding:22px 24px 0"><a name="sec{i:02d}"></a>{flowables_to_html(flows, max_rows)}</td></tr>'
        for i, (_, flows) in enumerate(sections, start=1)
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_lib.escape(cfg.REPORT_TITLE)} - {html_lib.escape(cw_label)}</title><style>{HTML_CSS}</style></head>
<body style="margin:0;padding:0;background:{cfg.THEME["page_bg"]};font-family:{_FONT};color:{cfg.THEME["text"]}">
<span style="display:none;max-height:0;overflow:hidden;opacity:0;font-size:1px">{html_lib.escape(preheader)}</span>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background:{cfg.THEME["page_bg"]}"><tr><td align="center" style="padding:16px 8px">
<table role="presentation" width="{BODY_PX + 48}" cellspacing="0" cellpadding="0" border="0" style="width:100%;max-width:{BODY_PX + 48}px;background:{cfg.THEME["paper"]}">
<tr><td style="background:{cfg.NAVY};padding:30px 24px 22px;border-bottom:4px solid {cfg.BRAND_COLOR}">
<div style="font-size:11px;letter-spacing:2px;color:{cfg.THEME["cover_kicker"]}">{html_lib.escape(cfg.COVER_KICKER)}</div>
<div style="font-size:28px;font-weight:bold;color:{cfg.THEME["header_text"]};padding:10px 0 4px">{html_lib.escape(cfg.REPORT_TITLE)}</div>
<div style="font-size:15px;color:{cfg.THEME["cover_sub"]}">{html_lib.escape(cw_label)}</div></td></tr>
<tr><td style="padding:14px 24px 0;font-size:12px;color:{cfg.GREY_DARK}">Report date: {report_date} &nbsp;|&nbsp; {html_lib.escape(cfg.REPORT_AUTHOR)} &nbsp;|&nbsp; {html_lib.escape(cfg.REPORT_AUTHOR_SUBTITLE)}</td></tr>
<tr><td style="padding:16px 24px 0"><div style="font-size:18px;font-weight:bold;color:{cfg.NAVY};padding-bottom:6px;border-bottom:2px solid {cfg.BRAND_COLOR};margin-bottom:8px">In this issue</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">{toc_rows}</table></td></tr>
{body}
<tr><td style="padding:26px 24px 22px"><div style="border-top:1px solid {cfg.THEME["grid"]};padding-top:12px;font-size:11px;line-height:15px;color:{cfg.THEME["neutral"]}">{html_lib.escape(cfg.REPORT_DISCLAIMER)}</div></td></tr>
</table></td></tr></table></body></html>"""


def embed_images(html: str, mode: str = "data", max_width: int = 1100) -> Tuple[str, Dict[str, bytes]]:
    """Resolve the chart-image placeholders.

        mode="data": images become base64 data URIs (one self-contained file; fine for browsers, Apple Mail,
                     Thunderbird, Outlook desktop; Gmail web and Outlook.com block data URIs).
        mode="cid":  images become cid: references; the returned dict {cid: PNG bytes} must be attached as
                     inline (multipart/related) parts. This is the most compatible way to e-mail HTML.
        Images are down-scaled to `max_width` pixels to keep the message small.

        Args:
            html (str): Value used to control or describe html for this operation.
            mode (str, optional): Value used to control or describe mode for this operation. Defaults to 'data'.
            max_width (int, optional): Value used to control or describe max width for this operation. Defaults to 1100.

        Returns:
            Tuple[str, Dict[str, bytes]]: Tuple of results described above.
    """
    from PIL import Image as PILImage

    images: Dict[str, bytes] = {}

    def png_bytes(path: str) -> bytes:
        """Load, shrink and optimise a chart PNG.

            Args:
                path (str): Filesystem path to the input or output file.

            Returns:
                bytes: bytes: Result described above.
        """
        im = PILImage.open(path)
        if im.width > max_width:
            im = im.resize((max_width, round(im.height * max_width / im.width)), PILImage.LANCZOS)
        buf = BytesIO()
        im.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    def repl(match: "re.Match[str]") -> str:
        """Replace one placeholder.

            Args:
                match ('re.Match[str]'): Value used to control or describe match for this operation.

            Returns:
                str: Text result described above.
        """
        path = match.group(1)
        data = png_bytes(path)
        if mode == "cid":
            cid = f"chart{len(images) + 1:02d}@newsletter"
            images[cid] = data
            return f"cid:{cid}"
        return "data:image/png;base64," + base64.b64encode(data).decode()

    return re.sub(r"@@IMG:(.+?)@@", repl, html), images
