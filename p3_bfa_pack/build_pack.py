"""Assemble the BFA pack from the pipeline's own configuration and its latest results.

Writes p3_bfa_pack/pack/*.csv, lineage.md and BFA_pack_workbook.xlsx. Because the mapping, the
rules and the results are read from the files the pipeline runs on, the pack cannot disagree
with the code.

Usage: python -m p3_bfa_pack.build_pack   (after the pipeline and the UAT tests have run)
"""
from __future__ import annotations

import duckdb
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from common.config import OUT
from p3_bfa_pack import pack_content as pc
from p3_bfa_pack.onboarding.pipeline import LAYOUT, ONBOARDING_DB, RULES, STM

PACK = OUT.parent / "p3_bfa_pack" / "pack"

LINEAGE = """# Data lineage: Freddie Mac feed to risk-weighted assets

```mermaid
flowchart LR
    subgraph SRC[Source: Freddie Mac SFLLD]
        O[orig_YYYYQn.txt<br/>31 fields, one row per loan]
        P[perf_YYYYQn.txt<br/>35 fields, one row per loan per month]
    end
    subgraph STG[Staging: schema onb]
        M[manifest<br/>file checks DQ-I04, DQ-C01, DQ-T01, DQ-T02]
        SO[stg_orig<br/>typed, not-available codes to NULL]
        SP[stg_perf<br/>typed, not-available codes to NULL]
        Q[dq_failure and perf_disposition<br/>quarantine and out of scope]
        X[xref_loan<br/>source id to surrogate key]
    end
    subgraph TGT[Canonical layer]
        L[loan_snapshot<br/>30 fields, built from stm.csv]
        C[control_totals<br/>DQ-R01, DQ-R02, DQ-R03]
    end
    subgraph ENG[RWA engine: Project 1]
        E[sa_engine.sql<br/>EAD, class, LTV, risk weight]
        R[rwa_sa<br/>RWA with Basel paragraph per row]
    end
    REF[(ref_* tables<br/>CRE20 risk weights, CCFs)]
    FX[(fx_rates)]
    O --> M --> SO
    P --> M --> SP
    SO --> Q
    SP --> Q
    SP --> X
    SO --> L
    SP --> L
    X --> L
    Q -. excludes .-> L
    L --> C
    L --> E
    REF --> E
    FX --> E
    E --> R
    R --> PBI[Power BI: RWA, movement, output floor]
```

## Field-level lineage of the critical data elements

| Reported measure | Engine field | Canonical field | Source field(s) | Rule |
|---|---|---|---|---|
| EAD | on_bs_net_eur | drawn_balance | perf.current_actual_upb | Direct; converted at the month-end USD rate |
| LTV | ltv | drawn_balance / property_value | perf.current_actual_upb, orig.original_upb, orig.original_ltv, perf.estimated_ltv | Value = original balance / original LTV, revised down only (D-04) |
| Exposure class | exposure_class | product_code | orig.occupancy_status | I to buy-to-let, else owner-occupied (D-02) |
| Defaulted | is_defaulted | days_past_due, default_flag | perf.current_loan_delinquency_status | Status 3 or more, or RA (D-03) |
| Risk weight | risk_weight, rw_basis | all of the above | all of the above | CRE20.82, CRE20.84, CRE20.107 |
| RWA | rwa_eur | all of the above | all of the above | EAD x risk weight |
"""


def frames() -> dict[str, pd.DataFrame]:
    f = {}
    f["Requirements"] = pd.DataFrame(pc.REQUIREMENTS, columns=["ID", "Type", "Requirement", "Priority", "Accepted by"])
    stm = pd.DataFrame(STM).rename(columns={
        "seq": "#", "target_field": "Target field", "target_type": "Target type", "source_file": "Source file",
        "source_fields": "Source field(s)", "rule_type": "Rule type", "transformation_sql": "Transformation (SQL, as executed)",
        "business_rule": "Business rule", "used_for": "Used for", "critical_data_element": "Critical data element", "log_ref": "Log ref"})
    f["Source-to-target mapping"] = stm
    used = {s.strip() for m in STM for s in m["source_fields"].split(";") if s.strip()}
    src = [(kind.title(), i, x["name"], x["type"], ", ".join(x.get("na", [])), pc.SOURCE_FIELD_DEFS[x["name"]],
            "Yes" if x["name"] in used else "No")
           for kind in ("origination", "performance") for i, x in enumerate(LAYOUT[kind]["fields"], 1)]
    f["Data dictionary - source"] = pd.DataFrame(src, columns=["File", "Position", "Field", "Type", "Not-available code", "Definition", "Mapped to target"])
    f["Data dictionary - target"] = pd.DataFrame(
        [(m["seq"], m["target_field"], m["target_type"], pc.TARGET_FIELD_DEFS[m["target_field"]], m["used_for"], m["critical_data_element"],
          "Data Office" if m["rule_type"] in ("CONSTANT", "LOOKUP") else "Credit Risk") for m in STM],
        columns=["#", "Field", "Type", "Definition", "Used for", "Critical data element", "Data owner"])
    rules = pd.DataFrame([(r["id"], r["principle"], r["dimension"], r["severity"], r["phase"], r["description"],
                           r.get("threshold_pct", 0.0), " ".join(r["sql"].split())) for r in RULES],
                         columns=["Rule", "BCBS 239 principle", "Dimension", "Severity", "Phase", "Rule description", "Threshold %", "Check (SQL, as executed)"])
    if ONBOARDING_DB.exists():
        con = duckdb.connect(str(ONBOARDING_DB), read_only=True)
        res = con.execute("SELECT rule_id AS Rule, population AS \"Records checked\", failed AS \"Records failed\", "
                          "ROUND(failed_pct, 3) AS \"Failed %\", outcome AS \"Result on sample load\" FROM onb.dq_result").df()
        con.close()
        rules = rules.merge(res, on="Rule", how="left")
        rules = rules[[c for c in rules.columns if c != "Check (SQL, as executed)"] + ["Check (SQL, as executed)"]]
    f["Data quality rules"] = rules.sort_values("Rule")
    uat = pd.DataFrame(pc.UAT, columns=["UAT ID", "Case", "Requirements", "Rules exercised", "Steps", "Expected result"])
    ev = OUT / "uat" / "uat_results.csv"
    if ev.exists():
        r = pd.read_csv(ev)[["uat_id", "result", "executed_at", "automated_test"]]
        uat = uat.merge(r.rename(columns={"uat_id": "UAT ID", "result": "Result", "executed_at": "Executed", "automated_test": "Automated test"}), on="UAT ID", how="left")
    f["UAT cases"] = uat
    trace = []
    for rid, typ, text, _, acc in pc.REQUIREMENTS:
        cases = [u for u in pc.UAT if rid in u[2]]
        rules_ = sorted({x.strip() for u in cases for x in u[3].split(",") if x.strip().startswith("DQ")})
        trace.append((rid, text, ", ".join(u[0] for u in cases) or acc, ", ".join(rules_) or "-"))
    f["Traceability"] = pd.DataFrame(trace, columns=["Requirement", "Text", "UAT cases", "Data quality rules"])
    f["Assumptions, gaps, decisions"] = pd.DataFrame(pc.LOG, columns=["ID", "Type", "Item", "Impact", "Owner", "Status"])
    return f


def write_workbook(f: dict[str, pd.DataFrame]) -> None:
    wb = Workbook(); wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    ws = wb.create_sheet("About")
    about = [("BFA pack: onboarding the Freddie Mac loan-level feed into the RWA engine", ""),
             ("Generated by", "python -m p3_bfa_pack.build_pack, from the pipeline's own configuration and latest results"),
             ("Source of the mapping tab", "p3_bfa_pack/onboarding/stm.csv (the pipeline builds its SQL from this file)"),
             ("Source of the rules tab", "p3_bfa_pack/onboarding/dq_rules.yaml (the pipeline runs these checks on every load)"),
             ("Source of the results", "out/onboarding.duckdb and out/uat/uat_results.csv, from the synthetic sample delivery"),
             ("Data", "Synthetic file in the Freddie Mac layout. No Freddie Mac data is included."),
             ("Tabs", ", ".join(f))]
    for r, (a, b) in enumerate(about, 1):
        ws.cell(r, 1, a).font = Font(name="Arial", bold=True, size=14 if r == 1 else 10); ws.cell(r, 2, b).font = Font(name="Arial", size=10)
    ws.column_dimensions["A"].width = 30; ws.column_dimensions["B"].width = 110
    for name, df in f.items():
        ws = wb.create_sheet(name[:31])
        for c, col in enumerate(df.columns, 1):
            cell = ws.cell(1, c, col); cell.font = Font(name="Arial", bold=True, color="FFFFFF", size=10)
            cell.fill = head_fill; cell.alignment = Alignment(wrap_text=True, vertical="top")
            longest = max([len(str(col))] + [len(str(v)) for v in df[col].head(200)])
            ws.column_dimensions[get_column_letter(c)].width = max(8, min(60, longest + 2))
        for r, row in enumerate(df.itertuples(index=False), 2):
            for c, v in enumerate(row, 1):
                cell = ws.cell(r, c, None if pd.isna(v) else (v.item() if hasattr(v, "item") else v))
                cell.font = Font(name="Arial", size=10); cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "B2"; ws.auto_filter.ref = ws.dimensions
    wb.save(PACK / "BFA_pack_workbook.xlsx")


def main() -> None:
    PACK.mkdir(parents=True, exist_ok=True)
    f = frames()
    names = {"Requirements": "02_requirements", "Source-to-target mapping": "03_source_to_target_mapping",
             "Data dictionary - source": "04a_data_dictionary_source", "Data dictionary - target": "04b_data_dictionary_target",
             "Data quality rules": "06_data_quality_rules", "UAT cases": "07_uat_cases", "Traceability": "08_traceability",
             "Assumptions, gaps, decisions": "09_assumptions_gaps_decisions"}
    for k, df in f.items():
        df.to_csv(PACK / f"{names[k]}.csv", index=False)
    (PACK / "05_lineage.md").write_text(LINEAGE)
    write_workbook(f)
    print("pack written:", ", ".join(f"{k} ({len(v)})" for k, v in f.items()))


if __name__ == "__main__":
    main()
