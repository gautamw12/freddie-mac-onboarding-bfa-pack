"""User acceptance tests for onboarding the Freddie Mac feed. One test per UAT case in the pack."""
import datetime as dt

import pandas as pd
import pytest

from p3_bfa_pack.onboarding.pipeline import LAYOUT, RULES, STM, LoadBlocked, run_onboarding

PERIOD_END = dt.date(2026, 11, 30)


@pytest.fixture(scope="module")
def usd(loaded):
    return loaded.execute("SELECT eur_rate FROM fx_rates WHERE currency = 'USD' AND snapshot_date = ?", [PERIOD_END]).fetchone()[0]


def golden(con, suffix):
    """Engine output for a golden loan at the November 2026 month-end (None if not loaded)."""
    df = con.execute("""SELECT s.*, l.property_value, l.drawn_balance FROM onb.xref_loan x
                        JOIN onb.loan_snapshot l ON l.loan_id = x.loan_id AND l.snapshot_date = ?
                        JOIN onb.rwa_sa s ON s.loan_id = x.loan_id
                        WHERE x.source_loan_id = ?""", [PERIOD_END, "F25Q1900000" + suffix]).df()
    return df.iloc[0] if len(df) else None


def failures(con, rule):
    return {r[0] for r in con.execute("SELECT loan_sequence_number FROM onb.dq_failure WHERE rule_id = ?", [rule]).fetchall()}


def planted(sample_files, rule):
    df = pd.read_csv(sample_files[0].parent / "planted_defects.csv", dtype=str)
    return set(df.loc[df.rule_id == rule, "loan_sequence_number"])


# ---- file-level controls -------------------------------------------------------------
def test_uat_01_clean_delivery_loads_and_control_totals_reconcile(loaded):
    """A delivery in the agreed layout loads, and record counts and balances reconcile source to target."""
    c = loaded.execute("SELECT * FROM onb.control_totals").df().iloc[0]
    assert c.loaded_rows > 0
    assert c.staged_rows == c.loaded_rows + c.quarantined_rows + c.out_of_scope_rows
    assert abs(float(c.staged_upb) - float(c.loaded_upb + c.quarantined_upb + c.out_of_scope_upb)) < 0.005
    res = loaded.execute("SELECT rule_id, outcome FROM onb.dq_result WHERE rule_id LIKE 'DQ-R%'").fetchall()
    assert all(o == "PASS" for _, o in res) and len(res) == 3


def test_uat_02_schema_drift_stops_the_load(workdir):
    """A file with an extra column is rejected before anything is loaded."""
    perf = workdir / "perf_2025Q1.txt"
    lines = perf.read_text().splitlines()
    perf.write_text("\n".join(line + "|EXTRA" for line in lines) + "\n")
    with pytest.raises(LoadBlocked, match="DQ-I04"):
        run_onboarding(workdir / "orig_2025Q1.txt", perf, period="2026-11", db_path=workdir / "t.duckdb")


def test_uat_03_stale_file_stops_the_load(workdir):
    """A performance file whose latest month is not the month being loaded is rejected."""
    with pytest.raises(LoadBlocked, match="DQ-T01"):
        run_onboarding(workdir / "orig_2025Q1.txt", workdir / "perf_2025Q1.txt", period="2026-12", db_path=workdir / "t.duckdb")


def test_uat_04_late_delivery_is_reported_but_loads(workdir):
    """A delivery received more than 15 days after month-end loads with a timeliness warning."""
    con = run_onboarding(workdir / "orig_2025Q1.txt", workdir / "perf_2025Q1.txt", period="2026-11",
                         received_at=dt.date(2026, 12, 20), db_path=workdir / "t.duckdb")
    assert con.execute("SELECT outcome FROM onb.dq_result WHERE rule_id = 'DQ-T02'").fetchone()[0] == "WARNING"
    assert con.execute("SELECT COUNT(*) FROM onb.loan_snapshot").fetchone()[0] > 0
    con.close()


# ---- record-level data quality ----------------------------------------------------------
def test_uat_05_duplicate_loans_are_quarantined(loaded, sample_files):
    """Loans that appear twice in the origination file are quarantined, not loaded twice."""
    dup = planted(sample_files, "DQ-I01")
    assert failures(loaded, "DQ-I01") == dup and len(dup) == 25
    n = loaded.execute("SELECT COUNT(*) FROM onb.xref_loan x JOIN onb.loan_snapshot l USING (loan_id) "
                       "WHERE x.source_loan_id IN (SELECT UNNEST(?))", [list(dup)]).fetchone()[0]
    assert n == 0
    assert loaded.execute("SELECT COUNT(*) FROM (SELECT loan_id, snapshot_date FROM onb.loan_snapshot GROUP BY 1, 2 HAVING COUNT(*) > 1)").fetchone()[0] == 0


def test_uat_06_orphan_performance_records_are_quarantined(loaded, sample_files):
    """Performance records with no origination record are quarantined."""
    assert failures(loaded, "DQ-C04") >= planted(sample_files, "DQ-C04")
    assert len(planted(sample_files, "DQ-C04")) == 30


def test_uat_07_invalid_values_are_quarantined(loaded, sample_files):
    """Negative or non-numeric balances, impossible LTVs, unknown delinquency codes and bad dates are quarantined."""
    for rule in ("DQ-A01", "DQ-A02", "DQ-A05", "DQ-A07", "DQ-I03"):
        got, want = failures(loaded, rule), planted(sample_files, rule)
        assert got == want and got, rule
    bad = loaded.execute("SELECT COUNT(*) FROM onb.loan_snapshot WHERE drawn_balance < 0").fetchone()[0]
    assert bad == 0


def test_uat_08_not_available_codes_become_null(loaded, sample_files):
    """Not-available codes (9999 score, 999 LTV) are stored as missing, never as numbers."""
    assert loaded.execute("SELECT COUNT(*) FROM onb.stg_orig WHERE credit_score = 9999 OR original_ltv = 999").fetchone()[0] == 0
    assert failures(loaded, "DQ-C06") == planted(sample_files, "DQ-C06")
    assert failures(loaded, "DQ-C07") == planted(sample_files, "DQ-C07") | {"F25Q19000004"}
    out = dict(loaded.execute("SELECT rule_id, outcome FROM onb.dq_result WHERE rule_id IN ('DQ-C06', 'DQ-C07')").fetchall())
    assert out == {"DQ-C06": "PASS", "DQ-C07": "PASS"}        # under the 2% and 1% thresholds


def test_uat_09_warnings_do_not_block(loaded, sample_files):
    """History gaps and unknown occupancy are reported as warnings and the records still load."""
    out = dict(loaded.execute("SELECT rule_id, outcome FROM onb.dq_result WHERE rule_id IN ('DQ-C05', 'DQ-A06')").fetchall())
    assert out == {"DQ-C05": "WARNING", "DQ-A06": "WARNING"}
    assert failures(loaded, "DQ-C05") <= planted(sample_files, "DQ-C05")
    unknown = list(planted(sample_files, "DQ-A06"))
    prods = loaded.execute("""SELECT DISTINCT l.product_code FROM onb.xref_loan x JOIN onb.loan_snapshot l USING (loan_id)
                              WHERE x.source_loan_id IN (SELECT UNNEST(?))""", [unknown]).fetchall()
    assert prods == [("MTG_OO",)]


# ---- mapping rules ---------------------------------------------------------------------------
def test_uat_10_occupancy_maps_to_product(loaded):
    """Investment properties map to buy-to-let; primary and second homes map to owner-occupied."""
    got = loaded.execute("""SELECT o.occupancy_status, l.product_code, COUNT(*) FROM onb.loan_snapshot l
                            JOIN onb.xref_loan x USING (loan_id) JOIN onb.stg_orig o ON o.loan_sequence_number = x.source_loan_id
                            WHERE o.occupancy_status IS NOT NULL GROUP BY 1, 2""").fetchall()
    assert {(a, b) for a, b, _ in got} == {("P", "MTG_OO"), ("S", "MTG_OO"), ("I", "MTG_BTL")}


def test_uat_11_delinquency_maps_to_days_past_due_and_default(loaded):
    """Status 0-2 are performing; status 3 or more, and RA, are defaulted."""
    got = loaded.execute("""SELECT p.current_loan_delinquency_status AS s, MIN(l.days_past_due), MAX(l.days_past_due), BOOL_OR(l.default_flag), BOOL_AND(l.default_flag)
                            FROM onb.loan_snapshot l JOIN onb.xref_loan x USING (loan_id)
                            JOIN onb.stg_perf p ON p.loan_sequence_number = x.source_loan_id AND LAST_DAY(p.monthly_reporting_period) = l.snapshot_date
                            GROUP BY 1""").fetchall()
    m = {r[0]: r[1:] for r in got}
    assert m["0"] == (0, 0, False, False) and m["1"] == (30, 30, False, False) and m["2"] == (60, 60, False, False)
    assert m["3"] == (91, 91, True, True) and m["RA"] == (180, 180, True, True)


def test_uat_12_terminated_loans_are_out_of_scope(loaded):
    """A loan prepaid in October is not in the November snapshot."""
    assert golden(loaded, "5") is None
    n = loaded.execute("""SELECT COUNT(*) FROM onb.loan_snapshot l JOIN onb.xref_loan x USING (loan_id)
                          WHERE x.source_loan_id = 'F25Q19000005' AND l.snapshot_date = DATE '2026-09-30'""").fetchone()[0]
    assert n == 1                                            # it was loaded while it was live


def test_uat_13_surrogate_keys_are_stable_across_loads(workdir):
    """Loading the same delivery twice gives the same keys and the same row counts (the load can be re-run)."""
    args = dict(orig_path=workdir / "orig_2025Q1.txt", perf_path=workdir / "perf_2025Q1.txt", period="2026-11", db_path=workdir / "t.duckdb")
    con = run_onboarding(**args)
    first = con.execute("SELECT source_loan_id, loan_id FROM onb.xref_loan ORDER BY 1").fetchall()
    n1 = con.execute("SELECT COUNT(*) FROM onb.loan_snapshot").fetchone()[0]
    con.close()
    con = run_onboarding(**args)
    assert con.execute("SELECT source_loan_id, loan_id FROM onb.xref_loan ORDER BY 1").fetchall() == first
    assert con.execute("SELECT COUNT(*) FROM onb.loan_snapshot").fetchone()[0] == n1
    con.close()


# ---- end to end: source file to risk-weighted assets -------------------------------------------
def test_uat_14_owner_occupied_ltv_50_gets_20_percent(loaded, usd):
    """Balance 150,000 on a 300,000 property (240,000 / 80%): LTV 50%, risk weight 20%, RWA = 150,000 x FX x 20%."""
    g = golden(loaded, "1")
    assert g.property_value == 300_000 and g.ltv == pytest.approx(0.50) and g.risk_weight == 0.20
    assert g.rwa_eur == pytest.approx(150_000 * usd * 0.20)


def test_uat_15_investment_property_ltv_85_gets_60_percent(loaded, usd):
    """Investment property, balance 255,000 on 300,000: LTV 85%, risk weight 60% (CRE20.84)."""
    g = golden(loaded, "2")
    assert g.exposure_class == "RRE_IPRE" and g.ltv == pytest.approx(0.85) and g.risk_weight == 0.60
    assert g.rwa_eur == pytest.approx(255_000 * usd * 0.60)


def test_uat_16_defaulted_loans_get_100_percent(loaded):
    """A loan 120+ days late and a loan whose property was acquired are both defaulted at 100% (CRE20.107)."""
    for suffix in ("3", "6"):
        g = golden(loaded, suffix)
        assert g.is_defaulted and g.reporting_class == "DEFAULTED" and g.risk_weight == 1.00


def test_uat_17_missing_ltv_falls_back_to_75_percent(loaded):
    """A loan with no LTV has no property value and takes the 75% fallback instead of failing."""
    g = golden(loaded, "4")
    assert pd.isna(g.property_value) and g.risk_weight == 0.75 and "no valid valuation" in g.rw_basis


def test_uat_18_property_value_is_revised_down_but_never_up(loaded):
    """A lower estimated value replaces the origination value; a higher one is ignored (CRE20.75)."""
    down, up = golden(loaded, "7"), golden(loaded, "8")
    assert down.property_value == 240_000 and down.ltv == pytest.approx(0.95) and down.risk_weight == 0.50
    assert up.property_value == 300_000 and up.ltv == pytest.approx(0.76) and up.risk_weight == 0.30


# ---- the pack itself -----------------------------------------------------------------------------
def test_uat_19_mapping_covers_every_target_field_and_only_real_source_fields(loaded):
    """Every field of the canonical layout has exactly one mapping row, and every source field named exists in the layout."""
    target = [r[0] for r in loaded.execute("DESCRIBE onb.loan_snapshot").fetchall()]
    assert target == [m["target_field"] for m in STM]
    from p1_rwa_engine.tests.conftest import DEFAULT_LOAN
    assert set(target) == set(DEFAULT_LOAN)                   # same layout the RWA engine is tested with
    known = {f["name"] for k in ("origination", "performance") for f in LAYOUT[k]["fields"]}
    for m in STM:
        for src in filter(None, (s.strip() for s in m["source_fields"].split(";"))):
            assert src in known, f"{m['target_field']} names unknown source field {src}"


def test_uat_20_every_rule_ran_and_every_critical_field_is_covered(loaded):
    """All data quality rules executed on the load, and each rule and critical data element is traceable."""
    ran = {r[0] for r in loaded.execute("SELECT rule_id FROM onb.dq_result").fetchall()}
    assert ran == {r["id"] for r in RULES} and len(ran) == 24
    assert {r["principle"][:2] for r in RULES} == {"P3", "P4", "P5"}
    cde = [m["target_field"] for m in STM if m["critical_data_element"] == "Y"]
    assert len(cde) >= 10
