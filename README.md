# BFA pack for onboarding a new data source

The business analysis pack for onboarding the Freddie Mac Single-Family Loan-Level Dataset into a Basel III RWA engine (bundled as `p1_rwa_engine`), together with a working pipeline that runs from the pack's own files.

![Data flow](docs/img/p3_data_flow.png)

## The pack

| Document | File |
|---|---|
| Business requirements document | [pack/01_BRD.md](p3_bfa_pack/pack/01_BRD.md) |
| Requirements (5 business, 11 functional, 4 non-functional) | p3_bfa_pack/pack/02_requirements.csv |
| Source-to-target mapping, 30 target fields | p3_bfa_pack/pack/03_source_to_target_mapping.csv |
| Data dictionary: 66 source fields, 30 target fields | p3_bfa_pack/04a and 04b in the same folder |
| Lineage diagram and field-level lineage | [pack/05_lineage.md](p3_bfa_pack/pack/05_lineage.md) |
| 24 data quality rules aligned to BCBS 239, with results | p3_bfa_pack/pack/06_data_quality_rules.csv |
| 20 UAT cases with steps, expected results and evidence | p3_bfa_pack/pack/07_uat_cases.csv |
| Traceability matrix | p3_bfa_pack/pack/08_traceability.csv |
| Assumptions, gaps, decisions and open questions | p3_bfa_pack/pack/09_assumptions_gaps_decisions.csv |
| All of the tables in one workbook | p3_bfa_pack/pack/BFA_pack_workbook.xlsx |

## Why the documents can be trusted

The pipeline reads three of the pack's files as configuration.

| File | Document it is | What the pipeline does with it |
|---|---|---|
| `p3_bfa_pack/onboarding/layout.yaml` | Source file layout | Builds typed staging tables and turns not-available codes into missing values |
| `p3_bfa_pack/onboarding/stm.csv` | Source-to-target mapping | Builds the transformation SQL from the `transformation_sql` column |
| `p3_bfa_pack/onboarding/dq_rules.yaml` | Data quality rules | Runs each rule's SQL on every load and records the result |

UAT-19 fails if the mapping and the loaded table disagree, so the mapping document cannot go stale.

## Result on the test delivery

374,176 performance rows staged; 369,830 loaded, 1,737 quarantined, 2,609 out of scope (terminated loans); balance reconciled to the cent. 17,240 live loans at 30 November 2026 give EAD of EUR 5.66bn and RWA of EUR 2.09bn at an average risk weight of 36.9%. All 20 UAT cases pass.

## The analysis that mattered

- **Property value is not in the source.** It is derived as original balance / original LTV and revised down, never up, using the estimated current LTV (CRE20.74-75).
- **Missing values are coded as numbers.** An LTV of 999 means not available. Loaded naively it would be an LTV of 999% and a 70% risk weight.
- **Delinquency is a month count.** Status 3 covers 90 to 119 days; Basel defaults at more than 90, so status 3 is treated as defaulted.
- **Three gaps stay open:** accrued interest, specific provisions and mortgage insurance. Each is logged with its effect on RWA.

## Test data

Freddie Mac's files need a registered account and may not be redistributed, so `make_sample.py` writes a synthetic delivery in the same layout: 20,008 loans over 21 months, 260 planted defects with an answer key, and eight golden loans with hand-calculable RWA. The pipeline accepts real files unchanged:

```bash
python -m p3_bfa_pack.onboarding.pipeline --orig orig_2025Q1.txt --perf perf_2025Q1.txt --period 2026-11
```

Before a first real load, confirm the field order in `layout.yaml` against Freddie Mac's official file layout; the order here follows the glossary of the General User Guide, Release 48.

## Run it

```bash
pip install -r requirements.txt
make all
```

Needs Python 3.11+. Takes under a minute: it writes the sample delivery, loads it, runs the 20 UAT cases and rebuilds the pack.

## Companion projects

Part of a three-project Basel III risk data portfolio that shares one synthetic bank: `basel3-rwa-engine` (RWA engine and movement analysis), `risk-finance-reconciliation` (ledger-to-risk reconciliation) and `freddie-mac-onboarding-bfa-pack` (business analysis pack). All data is synthetic.
