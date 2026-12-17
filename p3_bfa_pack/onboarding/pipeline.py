"""Onboarding pipeline for the Freddie Mac Single-Family Loan-Level Dataset.

The three documents in the BFA pack are also the configuration of this pipeline,
so the documentation and the code cannot drift apart:

  layout.yaml    the agreed file layout          -> typed staging tables
  stm.csv        the source-to-target mapping    -> the transformation SQL
  dq_rules.yaml  the data quality rules          -> the checks that run on every load

Flow: read files -> file checks (blockers) -> typed staging -> record checks ->
quarantine rejects -> transform to the canonical loan_snapshot layout ->
source-to-target control totals -> run the Project 1 RWA engine.

Usage: python -m p3_bfa_pack.onboarding.pipeline --orig data/freddie_sample/orig_2025Q1.txt \
           --perf data/freddie_sample/perf_2025Q1.txt --period 2026-11
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
from pathlib import Path

import duckdb
import pandas as pd
import yaml

from common.config import DATA, OUT
from p1_rwa_engine.run import load_reference, run_engine

HERE = Path(__file__).parent
LAYOUT = yaml.safe_load((HERE / "layout.yaml").read_text())
RULES = yaml.safe_load((HERE / "dq_rules.yaml").read_text())["rules"]
STM = list(csv.DictReader((HERE / "stm.csv").open()))
ONBOARDING_DB = OUT / "onboarding.duckdb"


class LoadBlocked(Exception):
    """A BLOCKER rule failed. Nothing was loaded."""


def _typed(field: dict) -> str:
    """SQL that turns one raw text column into its typed value, mapping not-available codes to NULL."""
    name, typ = field["name"], field["type"]
    v = f"NULLIF(TRIM({name}), '')"
    if field.get("na"):
        v = f"CASE WHEN TRIM({name}) IN ({', '.join(repr(c) for c in field['na'])}) THEN NULL ELSE {v} END"
    if typ == "YYYYMM":
        return f"CAST(TRY_STRPTIME({v} || '01', '%Y%m%d') AS DATE) AS {name}"
    if typ == "VARCHAR":
        return f"{v} AS {name}"
    return f"TRY_CAST({v} AS {typ}) AS {name}"


def _read_raw(con, kind: str, path: Path) -> tuple[int, int]:
    fields = LAYOUT[kind]["fields"]
    con.execute(f"""CREATE OR REPLACE TABLE onb.raw_{kind} AS
                    SELECT * FROM read_csv('{path}', delim='|', header=false, all_varchar=true, quote='',
                                           escape='', null_padding=true, strict_mode=false)""")
    cols = [r[0] for r in con.execute(f"DESCRIBE onb.raw_{kind}").fetchall()]
    rows = con.execute(f"SELECT COUNT(*) FROM onb.raw_{kind}").fetchone()[0]
    if len(cols) == len(fields):
        for old, f in zip(cols, fields):
            con.execute(f'ALTER TABLE onb.raw_{kind} RENAME COLUMN "{old}" TO {f["name"]}')
    return len(cols), rows


def stage(con, orig_path: Path, perf_path: Path, expected_period: dt.date, received_at: dt.date) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS onb")
    man = []
    for kind, path in (("origination", orig_path), ("performance", perf_path)):
        ncol, nrow = _read_raw(con, kind, Path(path))
        man.append((kind, Path(path).name, ncol, len(LAYOUT[kind]["fields"]), nrow))
    con.execute("""CREATE OR REPLACE TABLE onb.manifest (file_kind VARCHAR, file_name VARCHAR, column_count INT,
                   expected_column_count INT, row_count BIGINT, latest_period DATE, expected_period DATE, received_at DATE)""")
    for kind, name, ncol, exp, nrow in man:
        latest = None
        if kind == "performance" and ncol == exp:
            latest = con.execute("""SELECT MAX(CAST(TRY_STRPTIME(TRIM(monthly_reporting_period) || '01', '%Y%m%d') AS DATE))
                                    FROM onb.raw_performance""").fetchone()[0]
        con.execute("INSERT INTO onb.manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [kind, name, ncol, exp, nrow, latest, expected_period, received_at])


def build_typed(con) -> None:
    for kind, short in (("origination", "orig"), ("performance", "perf")):
        fields = LAYOUT[kind]["fields"]
        typed = ", ".join(_typed(f) for f in fields)
        raw = ", ".join(f"NULLIF(TRIM({f['name']}), '') AS raw_{f['name']}" for f in fields)
        con.execute(f"""CREATE OR REPLACE TABLE onb.stg_{short} AS
                        SELECT ROW_NUMBER() OVER () AS _rid, {typed}, {raw} FROM onb.raw_{kind}""")


def run_rules(con, phase: str) -> pd.DataFrame:
    """Run every rule of one phase, record the result and return it."""
    con.execute("""CREATE TABLE IF NOT EXISTS onb.dq_result (rule_id VARCHAR, principle VARCHAR, dimension VARCHAR,
                   severity VARCHAR, description VARCHAR, population BIGINT, failed BIGINT, failed_pct DOUBLE,
                   threshold_pct DOUBLE, outcome VARCHAR)""")
    con.execute("""CREATE TABLE IF NOT EXISTS onb.dq_failure (rule_id VARCHAR, loan_sequence_number VARCHAR,
                   monthly_reporting_period DATE, detail VARCHAR)""")
    for r in (x for x in RULES if x["phase"] == phase):
        con.execute("DELETE FROM onb.dq_result WHERE rule_id = ?; ", [r["id"]])
        con.execute("DELETE FROM onb.dq_failure WHERE rule_id = ?", [r["id"]])
        con.execute(f"""INSERT INTO onb.dq_failure
                        SELECT '{r['id']}', loan_sequence_number, CAST(monthly_reporting_period AS DATE), detail FROM ({r['sql']})""")
        failed = con.execute("SELECT COUNT(*) FROM onb.dq_failure WHERE rule_id = ?", [r["id"]]).fetchone()[0]
        pop = con.execute(f"SELECT COUNT(*) FROM {r['population']}").fetchone()[0]
        pct = 100.0 * failed / pop if pop else 0.0
        thr = float(r.get("threshold_pct", 0.0))
        outcome = "PASS" if pct <= thr else {"BLOCKER": "FAIL - LOAD STOPPED", "REJECT": "FAIL - RECORDS QUARANTINED",
                                             "WARN": "WARNING"}[r["severity"]]
        con.execute("INSERT INTO onb.dq_result VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [r["id"], r["principle"], r["dimension"], r["severity"], r["description"], pop, failed, pct, thr, outcome])
    res = con.execute("SELECT * FROM onb.dq_result ORDER BY rule_id").df()
    blocked = res[(res.outcome == "FAIL - LOAD STOPPED") & res.rule_id.isin([x["id"] for x in RULES if x["phase"] == phase])]
    if len(blocked):
        con.execute("DROP TABLE IF EXISTS onb.loan_snapshot; DROP TABLE IF EXISTS onb.rwa_sa")
        detail = con.execute("SELECT rule_id, detail FROM onb.dq_failure WHERE rule_id IN (SELECT UNNEST(?)) LIMIT 5",
                             [list(blocked.rule_id)]).fetchall()
        raise LoadBlocked("; ".join(f"{a}: {b}" for a, b in detail))
    return res


def transform(con) -> None:
    """Quarantine rejects, then build the canonical loan_snapshot from the source-to-target mapping."""
    reject_ids = [r["id"] for r in RULES if r["severity"] == "REJECT"]
    # Row-level disposition of every staged performance record
    con.execute("""
        CREATE OR REPLACE TABLE onb.perf_disposition AS
        WITH q AS (SELECT DISTINCT loan_sequence_number, monthly_reporting_period FROM onb.dq_failure
                   WHERE rule_id IN (SELECT UNNEST(?)))
        SELECT p._rid, p.loan_sequence_number, p.monthly_reporting_period, COALESCE(p.current_actual_upb, 0) AS upb,
               CASE WHEN p.loan_sequence_number IS NULL OR p.monthly_reporting_period IS NULL
                      OR EXISTS (SELECT 1 FROM q WHERE q.loan_sequence_number = p.loan_sequence_number
                                 AND (q.monthly_reporting_period IS NULL OR q.monthly_reporting_period = p.monthly_reporting_period))
                    THEN 'QUARANTINED'
                    WHEN p.zero_balance_code IS NOT NULL THEN 'OUT_OF_SCOPE'
                    ELSE 'LOADED' END AS disposition
        FROM onb.stg_perf p""", [reject_ids])
    # Stable surrogate keys: a source identifier keeps its key on every later load
    con.execute("""CREATE TABLE IF NOT EXISTS onb.xref_loan (source_system VARCHAR, source_loan_id VARCHAR,
                   loan_id BIGINT, first_loaded DATE)""")
    con.execute(f"""
        INSERT INTO onb.xref_loan
        SELECT '{LAYOUT['source_system']}', n.loan_sequence_number,
               (SELECT COALESCE(MAX(loan_id), 900000000000) FROM onb.xref_loan)
                   + ROW_NUMBER() OVER (ORDER BY n.loan_sequence_number), CURRENT_DATE
        FROM (SELECT DISTINCT loan_sequence_number FROM onb.perf_disposition WHERE disposition = 'LOADED') n
        WHERE NOT EXISTS (SELECT 1 FROM onb.xref_loan x WHERE x.source_loan_id = n.loan_sequence_number)""")
    select = ",\n               ".join(f"CAST({m['transformation_sql']} AS {m['target_type']}) AS {m['target_field']}" for m in STM)
    con.execute(f"""
        CREATE OR REPLACE TABLE onb.loan_snapshot AS
        SELECT {select}
        FROM onb.stg_perf p
        JOIN onb.perf_disposition d ON d._rid = p._rid AND d.disposition = 'LOADED'
        JOIN onb.stg_orig o ON o.loan_sequence_number = p.loan_sequence_number
        JOIN onb.xref_loan x ON x.source_loan_id = p.loan_sequence_number""")
    con.execute("""
        CREATE OR REPLACE TABLE onb.control_totals AS
        SELECT (SELECT COUNT(*) FROM onb.stg_perf)                                              AS staged_rows,
               (SELECT COUNT(*) FROM onb.loan_snapshot)                                         AS loaded_rows,
               COUNT(*) FILTER (WHERE disposition = 'QUARANTINED')                              AS quarantined_rows,
               COUNT(*) FILTER (WHERE disposition = 'OUT_OF_SCOPE')                             AS out_of_scope_rows,
               CAST(SUM(upb) AS DECIMAL(18,2))                                                  AS staged_upb,
               (SELECT CAST(COALESCE(SUM(drawn_balance), 0) AS DECIMAL(18,2)) FROM onb.loan_snapshot) AS loaded_upb,
               CAST(COALESCE(SUM(upb) FILTER (WHERE disposition = 'QUARANTINED'), 0) AS DECIMAL(18,2)) AS quarantined_upb,
               CAST(COALESCE(SUM(upb) FILTER (WHERE disposition = 'OUT_OF_SCOPE'), 0) AS DECIMAL(18,2)) AS out_of_scope_upb
        FROM onb.perf_disposition""")


def run_rwa(con, period_end: dt.date) -> None:
    con.execute(f"""CREATE OR REPLACE TABLE fx_rates AS SELECT CAST(snapshot_date AS DATE) AS snapshot_date, currency, eur_rate
                    FROM read_csv_auto('{DATA / 'fx_rates.csv'}', header=true)""")
    run_engine(con, f"SELECT * FROM onb.loan_snapshot WHERE snapshot_date = DATE '{period_end}'", period_end, "_onb_rwa")
    con.execute("CREATE OR REPLACE TABLE onb.rwa_sa AS SELECT * FROM _onb_rwa")


def run_onboarding(orig_path, perf_path, period: str, received_at: dt.date | None = None,
                   db_path=ONBOARDING_DB) -> duckdb.DuckDBPyConnection:
    """Load one delivery. `period` is the reporting month being loaded, as YYYY-MM."""
    expected = dt.date.fromisoformat(period + "-01")
    period_end = (pd.Timestamp(expected) + pd.offsets.MonthEnd(0)).date()
    con = duckdb.connect(str(db_path))
    load_reference(con)
    con.execute("CREATE SCHEMA IF NOT EXISTS onb")
    con.execute("DROP TABLE IF EXISTS onb.dq_result; DROP TABLE IF EXISTS onb.dq_failure")
    stage(con, orig_path, perf_path, expected, received_at or period_end + dt.timedelta(days=5))
    run_rules(con, "file")
    build_typed(con)
    run_rules(con, "pre")
    transform(con)
    run_rules(con, "post")
    run_rwa(con, period_end)
    return con


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orig", default=str(DATA / "freddie_sample" / "orig_2025Q1.txt"))
    ap.add_argument("--perf", default=str(DATA / "freddie_sample" / "perf_2025Q1.txt"))
    ap.add_argument("--period", default="2026-11")
    a = ap.parse_args()
    ONBOARDING_DB.unlink(missing_ok=True)
    con = run_onboarding(a.orig, a.perf, a.period)
    pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 70)
    print(con.execute("SELECT rule_id, severity, population, failed, ROUND(failed_pct, 3) AS failed_pct, outcome "
                      "FROM onb.dq_result ORDER BY rule_id").df().to_string(index=False))
    print(con.execute("SELECT * FROM onb.control_totals").df().T.to_string(header=False))
    print(con.execute("""SELECT reporting_class, COUNT(*) loans, ROUND(SUM(ead_eur) / 1e6, 1) AS ead_eur_m,
                         ROUND(SUM(rwa_eur) / 1e6, 1) AS rwa_eur_m, ROUND(100 * SUM(rwa_eur) / SUM(ead_eur), 1) AS avg_rw_pct
                         FROM onb.rwa_sa GROUP BY 1 ORDER BY 3 DESC""").df().to_string(index=False))
    con.close()


if __name__ == "__main__":
    main()
