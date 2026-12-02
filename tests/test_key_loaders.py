"""Offline tests for the API-key loaders: responses are mocked, so no key and no network are needed.

Run: python -m pytest tests -q   (or: python tests/test_key_loaders.py)
The mocks follow the vendors' documented formats (GIE manual v013, ENTSO-E guide, energyquantified library docs);
they prove the parsing logic, not that your key has access to a given curve or zone.
"""

from typing import Any
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loading as dl


def _gie_payload(kind: str, start: str, end: str) -> dict:
    """Daily AGSI (kind='agsi') or ALSI payload between two dates."""
    days = pd.date_range(start, end)
    rows = []
    for i, d in enumerate(days):
        season = 50 + 40 * np.sin((d.day_of_year - 100) / 365 * 2 * np.pi)
        if kind == "agsi":
            rows.append(
                {
                    "gasDayStartedOn": d.strftime("%Y-%m-%d"),
                    "gasInStorage": str(round(season * 11, 2)),
                    "full": str(round(season, 2)),
                    "injection": "3000" if d.month in range(4, 10) else "500",
                    "withdrawal": "200" if d.month in range(4, 10) else "4000",
                    "workingGasVolume": "1100",
                    "injectionCapacity": "6000",
                    "withdrawalCapacity": "9000",
                }
            )
        else:
            rows.append(
                {
                    "gasDayStart": d.strftime("%Y-%m-%d"),
                    "sendOut": str(12000 + 500 * np.sin(i / 20)),
                    "inventory": {"lng": "8000", "gwh": "50000"},
                    "dtmi": {"lng": "16000", "gwh": "100000"},
                    "dtrs": "20000",
                }
            )
    return {"last_page": 1, "total": len(rows), "data": rows}


class _Resp:
    """Minimal requests.Response stand-in."""

    def __init__(self, payload: Any = None, content: Any = b"", status: Any = 200) -> None:
        """Offline test helper."""
        self._payload, self.content, self.status_code = (payload, content, status)

    def json(self) -> Any:
        """Offline test helper."""
        return self._payload

    def raise_for_status(self) -> None:
        """Offline test helper."""
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_gie() -> None:
    """Offline test with mocked vendor responses."""
    today = pd.Timestamp.now().normalize()
    loader = dl.GasStorageLoader(API_KEY="x")

    def fake_get(url: Any, **kw: Any) -> Any:
        """Offline test helper."""
        assert kw["headers"]["x-key"] == "x"
        kind = "agsi" if "agsi" in url else "alsi"
        return _Resp(_gie_payload(kind, str(today - pd.DateOffset(years=6)), str(today - pd.Timedelta(days=1))))

    with mock.patch.object(dl.BaseLoader, "http_get", side_effect=fake_get):
        s = loader.get_gas_storage("EU")
        assert {"Fill %", "Inj cap GWh/d"} <= set(s.columns)
        assert len(loader.get_gas_storage_summary(["EU", "Germany"])) == 2
        assert loader.get_gas_storage_band("EU").shape[0] > 40
        flows = loader.get_gas_storage_flows("EU")
        assert flows["Inj utilisation %"].notna().all()
        out = loader.get_gas_storage_outlook("EU")
        assert len(out) == 3 and out["Flow run-rate %"].between(0, 100).all()
        lng = loader.get_lng("EU")
        assert abs(lng["Fill %"].iloc[-1] - 50) < 1e-06
        assert len(loader.get_lng_summary(["EU", "Spain"])) == 2
    try:
        dl.GasStorageLoader().get_gas_storage()
    except dl.MissingApiKey:
        pass
    else:
        raise AssertionError("missing key must raise MissingApiKey")


NS = 'xmlns="urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"'


def _period(start: str, end: str, res: str, values: list, amount: str = "quantity") -> str:
    """Offline test helper."""
    pts = "".join(
        (f"<Point><position>{i + 1}</position><{amount}>{v}</{amount}></Point>" for i, v in enumerate(values))
    )
    return f"<Period><timeInterval><start>{start}</start><end>{end}</end></timeInterval><resolution>{res}</resolution>{pts}</Period>"


def _doc(series: list, root: str = "GL_MarketDocument") -> bytes:
    """Offline test helper."""
    return f"<{root} {NS}>{''.join(series)}</{root}>".encode()


def _entsoe_fake(url: Any, params: Any = None, **kw: Any) -> Any:
    """Return plausible XML per documentType."""
    t = params["documentType"]
    s, e = ("2026-11-25T23:00Z", "2026-11-27T23:00Z")
    n = 48
    if t == "A44":
        assert params["in_Domain"] == params["out_Domain"] and params["contract_MarketAgreement.type"] == "A01"
        return _Resp(
            content=_doc(
                [f"<TimeSeries>{_period(s, e, 'PT60M', list(range(80, 80 + n)), 'price.amount')}</TimeSeries>"],
                "Publication_MarketDocument",
            )
        )
    if t == "A65":
        return _Resp(
            content=_doc(
                [
                    f"<TimeSeries><outBiddingZone_Domain.mRID>x</outBiddingZone_Domain.mRID>{_period(s, e, 'PT60M', [50000] * n)}</TimeSeries>"
                ]
            )
        )
    if t == "A69":
        return _Resp(
            content=_doc(
                [
                    f"<TimeSeries><MktPSRType><psrType>{params['psrType']}</psrType></MktPSRType>{_period(s, e, 'PT60M', [1000] * n)}</TimeSeries>"
                ]
            )
        )
    if t == "A75":
        series = []
        for psr, v in (("B16", 8000), ("B19", 20000), ("B18", 3000), ("B02", 9000), ("B04", 7000)):
            series.append(
                f"<TimeSeries><inBiddingZone_Domain.mRID>x</inBiddingZone_Domain.mRID><MktPSRType><psrType>{psr}</psrType></MktPSRType>{_period(s, e, 'PT15M', [v] * (n * 4))}</TimeSeries>"
            )
        series.append(
            f"<TimeSeries><outBiddingZone_Domain.mRID>x</outBiddingZone_Domain.mRID><MktPSRType><psrType>B10</psrType></MktPSRType>{_period(s, e, 'PT60M', [500] * n)}</TimeSeries>"
        )
        return _Resp(content=_doc(series))
    if t == "A11":
        v = 1500 if params["in_Domain"] == "10Y1001A1001A82H" else 400
        return _Resp(content=_doc([f"<TimeSeries>{_period(s, e, 'PT60M', [v] * n)}</TimeSeries>"]))
    if t == "A85":
        pts = "".join(
            (
                f"<Point><position>{i + 1}</position><imbalance_Price.amount>{100 + i}</imbalance_Price.amount><imbalance_Price.category>A04</imbalance_Price.category></Point>"
                for i in range(n * 4)
            )
        )
        return _Resp(
            content=f"<Balancing_MarketDocument {NS}><TimeSeries><Period><timeInterval><start>{s}</start><end>{e}</end></timeInterval><resolution>PT15M</resolution>{pts}</Period></TimeSeries></Balancing_MarketDocument>".encode()
        )
    if t in ("A77", "A80"):
        ts = "<TimeSeries><businessType>A54</businessType><Production_RegisteredResource.pSRType><psrType>B14</psrType><powerSystemResources><name>Test NPP</name><nominalP>1400</nominalP></powerSystemResources></Production_RegisteredResource.pSRType><Available_Period><timeInterval><start>2026-11-27T00:00Z</start><end>2026-12-05T00:00Z</end></timeInterval><Point><position>1</position><quantity>0</quantity></Point></Available_Period></TimeSeries>"
        return _Resp(
            content=f"<Unavailability_MarketDocument {NS}><docStatus><value>A05</value></docStatus>{ts}</Unavailability_MarketDocument>".encode()
        )
    raise AssertionError(t)


def test_entsoe() -> None:
    """Offline test with mocked vendor responses."""
    e = dl.EntsoeLoader(API_KEY="x")
    with mock.patch.object(dl.requests, "get", side_effect=_entsoe_fake):
        assert len(e.get_day_ahead_prices("FR")) == 48
        assert e.get_zone_price_comparison(["DE-LU", "FR"]).shape == (48, 2)
        assert e.get_load_forecast()["Forecast MW"].iloc[0] == 50000
        ws = e.get_wind_solar_forecast()
        assert ws["Wind"].iloc[0] == 2000
        gen = e.get_actual_generation()
        assert gen["Wind"].iloc[0] == 23000 and "Pumped storage" not in gen
        err = e.get_forecast_error()
        assert {"Wind fc", "Wind act", "Solar fc", "Solar act"} <= set(err.columns)
        flows = e.get_crossborder_flows(neighbors=["FR", "NL"])
        assert flows["Net"].iloc[0] == 2 * (1500 - 400)
        imb = e.get_imbalance_prices()
        assert imb["Imbalance"].iloc[0] == 100
        out = e.get_outages()
        assert out["Unavailable MW"].iloc[0] == 1400 and out["Type"].iloc[0] == "Nuclear"


def test_entsoe_ack_and_key() -> None:
    """Offline test with mocked vendor responses."""
    e = dl.EntsoeLoader(API_KEY="x")
    ack = b'<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-1:acknowledgementdocument:7:0"><Reason><code>999</code><text>No matching data found</text></Reason></Acknowledgement_MarketDocument>'
    with mock.patch.object(dl.requests, "get", return_value=_Resp(content=ack)):
        try:
            e.get_day_ahead_prices()
        except RuntimeError as exc:
            assert "No matching data" in str(exc)
        else:
            raise AssertionError
    with mock.patch.object(dl.requests, "get", return_value=_Resp(content=b"", status=401)):
        try:
            e.get_day_ahead_prices()
        except RuntimeError as exc:
            assert "rejected" in str(exc)
        else:
            raise AssertionError


class _FakeTS:
    """Stand-in for an energyquantified Timeseries."""

    def __init__(self, start: Any, periods: Any, freq: Any, base: Any) -> None:
        """Offline test helper."""
        self.idx = pd.date_range(start, periods=periods, freq=freq, tz="Europe/Berlin")
        self.base = base

    def to_pandas_dataframe(self, name: Any = None, single_level_header: Any = False) -> Any:
        """Offline test helper."""
        return pd.DataFrame({name: self.base + np.arange(len(self.idx)) % 24}, index=self.idx)


def _fake_eq() -> SimpleNamespace:
    """Offline test helper."""
    today = pd.Timestamp.now().normalize()
    curve = lambda n: SimpleNamespace(
        name=n,
        curve_type=SimpleNamespace(name="TIMESERIES"),
        area="DE",
        frequency=SimpleNamespace(name="PT15M"),
        unit="MWh/h",
        subscription="FREEMIUM",
    )

    def curves(q: Any = None, curve_type: Any = None, only_subscribed: Any = None, page_size: Any = 10) -> Any:
        """Offline test helper."""
        return [curve("DE Wind Power Production MWh/h 15min Actual")] if "Wind" in q or "wind" in q else [curve(q)]

    def load(name: Any, **kw: Any) -> Any:
        """Offline test helper."""
        return _FakeTS(today - pd.Timedelta(days=14), 14 * 24, "h", 1000)

    periods = [
        SimpleNamespace(
            begin=pd.Timestamp("2026-12-01", tz="Europe/Berlin"),
            end=pd.Timestamp("2027-01-01", tz="Europe/Berlin"),
            value=95.0,
        ),
        SimpleNamespace(
            begin=pd.Timestamp("2027-01-01", tz="Europe/Berlin"),
            end=pd.Timestamp("2027-04-01", tz="Europe/Berlin"),
            value=92.0,
        ),
        SimpleNamespace(
            begin=pd.Timestamp("2027-01-01", tz="Europe/Berlin"),
            end=pd.Timestamp("2028-01-01", tz="Europe/Berlin"),
            value=88.0,
        ),
    ]
    return SimpleNamespace(
        metadata=SimpleNamespace(curves=curves),
        timeseries=SimpleNamespace(load=load),
        instances=SimpleNamespace(
            latest=lambda name, frequency=None: _FakeTS(today, 7 * 24, "h", 2000),
            relative=lambda name, **kw: _FakeTS(today - pd.Timedelta(days=14), 14 * 24, "h", 1100),
            tags=lambda name: {"gfs", "ec"},
        ),
        ohlc=SimpleNamespace(
            load_front_as_timeseries=lambda name, **kw: _FakeTS(today - pd.Timedelta(days=90), 90, "D", 90),
            latest_as_periods=lambda name: SimpleNamespace(data=periods),
        ),
    )


def test_energyquantified() -> None:
    """Offline test with mocked vendor responses."""
    eq = dl.EnergyQuantifiedLoader(API_KEY="x")
    eq._cache["client"] = _fake_eq()
    with mock.patch.object(dl.EnergyQuantifiedLoader, "_frequency", return_value=None):
        assert eq.resolve_curve("de wind") == "DE Wind Power Production MWh/h 15min Actual"
        assert "DE wind power" in eq.get_actuals_table().columns
        assert "DE solar power" in eq.get_forecast_table().columns
        acc = eq.get_forecast_accuracy()
        assert "DE wind power fc" in acc.columns and "DE wind power act" in acc.columns
        assert len(eq.get_front_month()) == 90
        fwd = eq.get_forward_curve()
        assert list(fwd["Period"]) == ["Month", "Quarter", "Year"]
        assert list(fwd["Contract"]) == ["Dec-26", "Q1-27", "Cal-27"]
    assert not eq.search_curves.__doc__ is None


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
