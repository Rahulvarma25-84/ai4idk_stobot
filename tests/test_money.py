import io
from datetime import date

import pandas as pd
import pytest

from money import importers, portfolio as pf
from money.nav import asset_class, parse_amfi


@pytest.fixture(autouse=True)
def scratch_db(tmp_path, monkeypatch):
    monkeypatch.setenv("BUZZFLOW_DB", str(tmp_path / "t.db"))


def navs(code=1001, nav=20.0, name="Test Flexi Cap Fund - Direct Plan - Growth",
         category="Equity Scheme - Flexi Cap Fund"):
    return pd.DataFrame({"code": [code], "name": [name], "nav": [nav], "nav_date": [pd.Timestamp("2026-12-24")],
                         "category": [category], "asset_class": [asset_class(category, name)]})


# ── returns ────────────────────────────────────────────────────────────────

def test_xirr_matches_simple_compounding():
    r = pf.xirr([(date(2024, 1, 1), -1000), (date(2026, 1, 1), 1210)])
    assert r == pytest.approx(0.10, abs=2e-3)  # 731 days, ~10%/yr


def test_xirr_withheld_under_a_year_and_without_both_signs():
    assert pf.xirr([(date(2026, 1, 1), -1000), (date(2026, 6, 1), 1100)]) is None
    assert pf.xirr([(date(2020, 1, 1), -1000), (date(2026, 1, 1), -10)]) is None


def test_fifo_cost_basis_after_partial_sale():
    txns = [{"date": "2024-01-01", "kind": "BUY", "amount": 1000, "units": 100},
            {"date": "2024-06-01", "kind": "SIP", "amount": 1500, "units": 100},
            {"date": "2025-01-01", "kind": "SELL", "amount": 1800, "units": -120}]
    p = pf.position(txns)
    assert p["units"] == pytest.approx(80)
    assert p["invested"] == pytest.approx(80 * 15)          # oldest 100 @10 and 20 @15 sold
    assert p["realised"] == pytest.approx(1800 - (1000 + 20 * 15))


# ── SIP schedule ───────────────────────────────────────────────────────────

def test_sip_due_dates_clamp_to_month_end():
    d = pf.sip_due_dates(date(2026, 1, 31), 31, date(2026, 4, 30))
    assert d == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)]


def test_sip_due_dates_start_mid_month_and_end():
    d = pf.sip_due_dates(date(2026, 1, 10), 5, date(2026, 12, 31), end=date(2026, 4, 4))
    assert d == [date(2026, 2, 5), date(2026, 3, 5)]


def test_sip_installments_recorded_once_and_skip_unpublished_nav():
    sid = pf.add_sip(1001, "Test Fund", 5000, 5, date(2026, 9, 5))
    calls = []

    def lookup(d, codes):
        calls.append(d)
        return {} if d == date(2026, 12, 5) else {1001: (20.0, d)}  # Dec NAV "not yet published"

    made = pf.generate_sip_installments(today=date(2026, 12, 6), nav_lookup=lookup)
    assert [m["date"] for m in made] == ["2026-09-05", "2026-10-05", "2026-11-05"]
    assert made[0]["units"] == pytest.approx(5000 * (1 - pf.STAMP_DUTY) / 20.0)
    assert all(m["sip_id"] == sid for m in made)
    again = pf.generate_sip_installments(today=date(2026, 12, 6), nav_lookup=lookup)
    assert again == []  # Dec still pending, nothing duplicated
    assert len(pf.mf_txns(1001)) == 3


def test_sip_due_date_covered_by_imported_purchase():
    pf.add_sip(1001, "Test Fund", 5000, 5, date(2026, 11, 5))
    pf.add_mf_txns([{"code": 1001, "date": "2026-11-06", "kind": "SIP", "amount": 5000, "units": 250,
                     "source": "cas", "folio": "F1"}])
    made = pf.generate_sip_installments(today=date(2026, 11, 30), nav_lookup=lambda d, c: {1001: (20.0, d)})
    assert made == []


def test_cas_period_is_authoritative_and_bounced_sip_is_flagged():
    pf.add_sip(1001, "Test Fund", 5000, 5, date(2026, 8, 5))
    # CAS up to 30 Nov has Aug, Sep and Nov installments: October bounced
    pf.add_mf_txns([{"code": 1001, "date": d, "kind": "SIP", "amount": 4999.75, "units": 250, "source": "cas",
                     "folio": "F1"} for d in ("2026-08-05", "2026-09-07", "2026-11-05")])
    pf.set_setting("cas_statement_to", "2026-11-30")
    made = pf.generate_sip_installments(today=date(2026, 12, 6), nav_lookup=lambda d, c: {1001: (20.0, d)})
    assert [m["date"] for m in made] == ["2026-12-05"]  # no estimate re-created for the bounced October date
    missed = pf.missed_sips(today=date(2026, 12, 6))
    assert [m["due"] for m in missed] == ["2026-10-05"]


# ── summary & checks ───────────────────────────────────────────────────────

def test_summary_values_holdings_and_flags():
    pf.add_mf_txns([{"code": 1001, "date": "2024-01-05", "kind": "BUY", "amount": 10000, "units": 1000,
                     "source": "manual"}])
    pf.upsert_stock("ABC", 100, 100.0)
    s = pf.summary(navs=navs(nav=15.0), quotes={"ABC": {"close": 120.0, "prev": 118.0, "date": "2026-12-24"}},
                   today=date(2026, 12, 27))
    assert s["mf"]["value"] == pytest.approx(15000)
    assert s["mf"]["xirr"] is not None
    assert s["stocks"]["holdings"][0]["gain"] == pytest.approx(2000)
    assert s["stocks"]["holdings"][0]["day_change"] == pytest.approx(200)
    assert s["totals"]["value"] == pytest.approx(27000)
    assert s["allocation"] == {"Equity": 100.0}
    assert any("ABC is 44%" in c["text"] for c in s["checks"])  # concentration flag


def test_regular_plan_and_duplicate_category_flags():
    pf.add_mf_txns([{"code": 1, "date": "2025-01-01", "kind": "BUY", "amount": 1000, "units": 100, "source": "manual"},
                    {"code": 2, "date": "2025-01-01", "kind": "BUY", "amount": 1000, "units": 100, "source": "manual"}])
    n = pd.concat([navs(1, 11, "Alpha Flexi Cap Fund - Regular Plan - Growth"),
                   navs(2, 12, "Beta Flexi Cap Fund - Direct Plan - Growth")])
    s = pf.summary(navs=n, quotes={}, today=date(2026, 12, 27))
    texts = " ".join(c["text"] for c in s["checks"])
    assert "Regular plan" in texts and "same category" in texts


# ── AMFI parsing ───────────────────────────────────────────────────────────

def test_parse_amfi_navall_and_history_formats():
    navall = """Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Large Cap Fund)

Some AMC Mutual Fund

100;INF000A01;-;Some Large Cap Fund - Direct Plan - Growth;123.45;24-Dec-2026
"""
    df = parse_amfi(navall)
    assert df.loc[0, "code"] == 100 and df.loc[0, "nav"] == 123.45
    assert df.loc[0, "category"] == "Equity Scheme - Large Cap Fund" and df.loc[0, "amc"] == "Some AMC Mutual Fund"
    hist = """Scheme Code;Scheme Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Date

Open Ended Schemes ( Debt Scheme - Overnight Fund )

X Mutual Fund
200;X OVERNIGHT FUND;Direct Plan;Growth;INF1;;1001.5;05-Dec-2026
"""
    h = parse_amfi(hist)
    assert h.loc[0, "name"] == "X OVERNIGHT FUND - Direct Plan - Growth" and h.loc[0, "nav"] == 1001.5
    assert asset_class(h.loc[0, "category"], h.loc[0, "name"]) == "Debt"


# ── importers ──────────────────────────────────────────────────────────────

EQ = pd.DataFrame({"symbol": ["RELIANCE", "TCS", "M&M"], "name": ["Reliance Industries Limited",
                   "Tata Consultancy Services Limited", "Mahindra & Mahindra Limited"],
                   "isin": ["INE002A01018", "INE467B01029", "INE101A01026"]})


def test_groww_style_xlsx_with_preamble(monkeypatch):
    monkeypatch.setattr(importers, "equity_list", lambda: EQ)
    rows = [["Name", "Some Person", None, None], ["Unique Client Code", "123", None, None],
            ["Holdings statement as on 27-12-2026", None, None, None], [None, None, None, None],
            ["Stock Name", "ISIN", "Quantity", "Average buy price"],
            ["RELIANCE INDUSTRIES LTD", "INE002A01018", 10, "2,450.50"],
            ["MAHINDRA & MAHINDRA LTD", None, 5, 1500],
            ["UNKNOWN CO", "INE999Z01011", 3, 10],
            [None, None, None, None], ["Total", None, None, 99999]]
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, header=False, index=False)
    out, problems = importers.parse_holdings(buf.getvalue(), "holdings.xlsx")
    assert [(r["symbol"], r["qty"], r["avg_price"]) for r in out] == [("RELIANCE", 10, 2450.5), ("M&M", 5, 1500)]
    assert len(problems) == 1 and "UNKNOWN CO" in problems[0]


def test_zerodha_style_csv(monkeypatch):
    monkeypatch.setattr(importers, "equity_list", lambda: EQ)
    csv = b"Instrument,Qty.,Avg. cost,LTP,Cur. val\nTCS,4,3500,4000,16000\nRELIANCE-BE,2,2400,2500,5000\n"
    out, problems = importers.parse_holdings(csv, "holdings.csv")
    assert [(r["symbol"], r["qty"]) for r in out] == [("TCS", 4), ("RELIANCE", 2)] and not problems


def test_cas_mapping_from_casparser_model():
    casparser = pytest.importorskip("casparser")
    from casparser.types import CASData
    data = CASData.model_validate({
        "statement_period": {"from": "01-Jan-2020", "to": "27-Dec-2026"},
        "investor_info": {"name": "X", "email": "x@example.com", "address": "-", "mobile": "-"},
        "cas_type": "DETAILED", "file_type": "CAMS",
        "folios": [{"folio": "123/45", "amc": "Test AMC", "PAN": None, "KYC": None, "PANKYC": None,
                    "schemes": [{"scheme": "Test Flexi Cap - Direct Growth", "rta_code": "X1", "rta": "CAMS",
                                 "isin": "INF000X01", "amfi": "1001", "open": 0, "close": 150,
                                 "close_calculated": 150,
                                 "valuation": {"date": "2026-12-27", "nav": 20, "value": 3000},
                                 "transactions": [
                                     {"date": "2024-01-05", "description": "SIP", "amount": 1000, "units": 100,
                                      "nav": 10, "balance": 100, "type": "PURCHASE_SIP"},
                                     {"date": "2024-01-05", "description": "Stamp", "amount": 0.05,
                                      "type": "STAMP_DUTY_TAX"},
                                     {"date": "2025-01-05", "description": "Redeem", "amount": -500,
                                      "units": -25, "nav": 20, "balance": 75, "type": "REDEMPTION"},
                                     {"date": "2025-02-05", "description": "SIP", "amount": 1500, "units": 75,
                                      "nav": 20, "balance": 150, "type": "PURCHASE_SIP"}]}]}]})
    cas = data.model_dump(mode="json", by_alias=True)
    txns, problems, end = importers.cas_to_txns(cas, {})
    assert end == "2026-12-27" and not problems
    assert [(t["kind"], t["units"], t["amount"]) for t in txns] == [
        ("SIP", 100, 1000), ("TAX", 0, 0.05), ("SELL", -25, 500), ("SIP", 75, 1500)]
    assert pf.add_mf_txns(txns) == 4 and pf.add_mf_txns(txns) == 0  # re-import adds nothing
    assert pf.position(pf.mf_txns(1001))["units"] == pytest.approx(150)
