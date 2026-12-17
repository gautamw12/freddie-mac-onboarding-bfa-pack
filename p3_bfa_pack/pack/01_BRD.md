# BRD: Onboarding the Freddie Mac loan-level feed into the RWA engine

17 December 2026

## Summary

The Freddie Mac Single-Family Loan-Level Dataset can be loaded into the existing Basel III RWA engine with no change to the engine. A prototype pipeline has been built and all 20 UAT cases pass on a synthetic delivery in the Freddie Mac layout.

| Item | Position |
| --- | --- |
| Source | Freddie Mac Single-Family Loan-Level Dataset, Standard dataset: one origination file (31 fields) and one monthly performance file (35 fields) per origination quarter |
| Target | The canonical `loan_snapshot` layout (30 fields) read by the RWA engine |
| Mapping | 30 target fields: 13 taken or derived from source, 2 from a key cross-reference, 15 constants or defaults |
| Data quality | 24 rules aligned to BCBS 239 principles 3, 4 and 5; 6 stop the load, 10 quarantine records, 8 warn |
| First test load | 374,176 performance rows staged; 369,830 loaded, 1,737 quarantined, 2,609 out of scope; balance reconciles to the cent |
| Result | 17,240 live loans at 30 November 2026: EAD EUR 5.66bn, RWA EUR 2.09bn, average risk weight 36.9% |
| Open before go-live | 3 gaps (accrued interest, provisions, mortgage insurance) and 3 open questions, listed below |

The test data is synthetic. Freddie Mac’s files need a registered account and were not used.

## Background and business need

The RWA engine calculates standardised credit RWA from a single canonical loan table. Today that table is fed only by the bank’s own book. Credit Risk wants to add a US residential mortgage portfolio delivered in the Freddie Mac file layout.

The engine’s rules for residential real estate depend on four things: the balance, the property value, whether repayment depends on rental income, and whether the loan is in default. The Freddie Mac files hold none of these in the form the engine needs. Property value is not supplied at all, delinquency is a month count, and missing values are coded as numbers such as 999. A naive load would turn a missing LTV into an LTV of 999%.

This document sets out what the onboarding must do, how each target field is derived, which checks protect the regulatory numbers, and how the result was tested.

## Scope

| In scope | Out of scope |
| --- | --- |
| Standard dataset: fixed-rate single-family mortgages | Non-standard dataset (adjustable-rate, interest-only and other loans) |
| Origination and monthly performance files | Loss and recovery fields after disposal |
| Live loans at each month-end | Terminated loans (zero balance code present), counted in the controls as out of scope |
| Standardised credit RWA under CRE20 | Recognition of mortgage insurance as credit protection (gap G-03) |
| Simulated internal-model RWA from illustrative PD and LGD bands | A validated IRB model for this portfolio |
| File, record and reconciliation controls | Automated file transfer from Freddie Mac; files are placed in a folder by hand |

## Stakeholders and responsibilities

Roles are those a bank would assign. In this portfolio project one person played all of them.

| Role | Responsibility | Signs off |
| --- | --- | --- |
| Head of Credit Risk Reporting (sponsor) | Owns the business need and the regulatory treatment decisions D-02 to D-04 | BRD, UAT |
| Regulatory Policy | Confirms the Basel interpretation behind each mapping rule | Mapping decisions |
| Finance | Supplies accrued interest and provisions (gaps G-01, G-02); owns entity and currency assumptions | Gaps closed |
| Chief Data Office | Owns the data dictionary, critical data elements and the BCBS 239 rule set | Dictionary, rules |
| Risk Technology | Builds and runs the pipeline; owns the layout configuration | Technical design |
| Business analyst | Writes this pack, runs UAT, keeps the traceability matrix | - |

## Data flow and lineage

A delivery passes file checks, then record checks, then a source-to-target reconciliation before the engine reads it.

![Data flow](../../docs/img/p3_data_flow.png)

See also [05_lineage.md](05_lineage.md).

A blocker at stage 2 or 3 stops the load. A rejected record goes to quarantine and the rest carry on. Field-level lineage for the eight critical data elements is in the mapping table below; every RWA row also stores the Basel paragraph that set its risk weight.

## Business requirements

| ID | Requirement | Priority | Accepted by |
| --- | --- | --- | --- |
| BR-01 | Calculate standardised credit RWA for the portfolio every month-end using the existing engine, with no change to the engine | Must | UAT-14 to UAT-18 |
| BR-02 | Report the portfolio in the RWA movement analysis, so a loan keeps the same identity from month to month | Must | UAT-13 |
| BR-03 | Stop a bad delivery before it reaches regulatory numbers, and quarantine bad records without holding up good ones | Must | UAT-02 to UAT-09 |
| BR-04 | Evidence completeness and accuracy of every load with source-to-target control totals | Must | UAT-01 |
| BR-05 | Make every reported number traceable to a source field, a mapping rule and a Basel paragraph | Must | UAT-19, UAT-20 |

## Functional requirements

| ID | Requirement | Accepted by |
| --- | --- | --- |
| FR-01 | Read the pipe-delimited origination and performance files, which have no header row, using a configurable layout | UAT-01 |
| FR-02 | Reject the delivery if a file’s column count differs from the agreed layout | UAT-02 |
| FR-03 | Reject the delivery if the latest reporting month is not the month being loaded | UAT-03 |
| FR-04 | Convert not-available codes (9999, 999, 99, 9, XX) to missing values before any calculation | UAT-08 |
| FR-05 | Quarantine records that fail a reject rule, with the rule and reason, and load the rest | UAT-05, 06, 07 |
| FR-06 | Give each source loan a stable surrogate key through a cross-reference table | UAT-13 |
| FR-07 | Transform staged data to the canonical layout exactly as the source-to-target mapping states | UAT-10, 11, 19 |
| FR-08 | Exclude terminated loans from the snapshot and count them as out of scope in the control totals | UAT-12 |
| FR-09 | Derive the regulatory property value as the origination value, revised down but never up | UAT-18 |
| FR-10 | Load a loan with no usable LTV at the fallback risk weight and report it, instead of rejecting it | UAT-17 |
| FR-11 | Record the result of every data quality rule on every load | UAT-20 |

## Non-functional requirements

| ID | Requirement | Evidence |
| --- | --- | --- |
| NFR-01 | A load can be re-run for the same delivery and gives the same result | UAT-13 |
| NFR-02 | Files arrive within 15 calendar days of month-end; later arrival is reported | UAT-04 |
| NFR-03 | A quarterly delivery of about 400,000 performance rows loads in under 2 minutes on a laptop | Measured at about 5 seconds |
| NFR-04 | Layout, mapping and rules are configuration files under version control, so changing them needs no code change (BCBS 239 principle 6) | UAT-19 |

## Source-to-target mapping

Eight of the 30 target fields are critical data elements that drive RWA for this portfolio. Their rules are below. The full mapping, with the SQL as executed, is in the pack workbook (tab Source-to-target mapping) and in `stm.csv`, the file the pipeline builds its transformation from.

| Target field | Source field(s) | Rule | Why it matters |
| --- | --- | --- | --- |
| `snapshot_date` | perf.monthly\_reporting\_period | Last day of the reporting month | Selects the FX rate and the floor calibration |
| `loan_id` | loan\_sequence\_number | Surrogate key from the cross-reference table | Joins months for the movement analysis |
| `product_code` | orig.occupancy\_status | I maps to buy-to-let; P, S and unknown map to owner-occupied | Chooses the risk-weight table: CRE20.82 or CRE20.84 |
| `drawn_balance` | perf.current\_actual\_upb | Direct | EAD and the LTV numerator |
| `days_past_due` | perf.current\_loan\_delinquency\_status | Status 0, 1, 2 give 0, 30, 60 days; status 3 or more gives n x 30 + 1; RA gives 180 | Default under CRE20.104 |
| `default_flag` | perf.current\_loan\_delinquency\_status | True when status is 3 or more, or RA | Defaulted risk weight, CRE20.107 |
| `property_value_origination` | orig.original\_upb, orig.original\_ltv | Original balance / original LTV; missing when LTV is not available | LTV denominator |
| `property_value` | the two above, plus perf.current\_actual\_upb and perf.estimated\_ltv | Lower of origination value and balance / estimated LTV | Regulatory LTV under CRE20.74-75 |

Three source features need care.

- **Not-available codes are numbers.** A credit score of 9999 or an LTV of 999 means missing. The layout file lists the code for each field and staging turns it into a missing value.
- **Property value is not supplied.** It is derived, and original balance is rounded to USD 1,000 in the source, so the value is accurate to about 0.5%.
- **Delinquency is a month count.** Status 3 covers 90 to 119 days. Basel defaults a loan at more than 90 days, so status 3 is treated as defaulted (decision D-03).

## Data quality rules

The pipeline runs 24 rules on every load. On the test delivery 14 passed, 8 quarantined records and 2 raised warnings; every failure was a defect planted in the sample on purpose.

| BCBS 239 principle | Rules | What they check |
| --- | --- | --- |
| 3 Accuracy and integrity | DQ-I01 to I04, DQ-A01 to A08, DQ-R01, DQ-R02 | Unique keys, identifier format, schema conformity, valid ranges and codes, date consistency, source-to-target reconciliation of counts and balances |
| 4 Completeness | DQ-C01 to C07, DQ-R03 | Non-empty files, mandatory fields, every performance record has an origination record, no gaps in history, not-available rates under threshold, critical fields populated in the target |
| 5 Timeliness | DQ-T01, DQ-T02 | The file covers the month being loaded; it arrived within 15 days of month-end |

Each rule has one of three severities.

| Severity | Effect | Rules |
| --- | --- | --- |
| Blocker | The load stops and nothing is loaded | 6: schema drift, empty file, stale file, and the three reconciliation checks |
| Reject | Failing records are quarantined with the rule and reason; the rest load | 10 |
| Warn | Everything loads and the failures are reported | 8 |

Results that did not pass on the test delivery:

| Rule | Check | Records failed | Outcome |
| --- | --- | --- | --- |
| DQ-I01 | Loan identifier unique in the origination file | 25 | Quarantined |
| DQ-I02 | One performance record per loan per month | 31 | Quarantined |
| DQ-I03 | Identifier format | 8 | Quarantined |
| DQ-A01 | Balance numeric and not negative | 22 | Quarantined |
| DQ-A02 | Original LTV between 1 and 200 | 12 | Quarantined |
| DQ-A05 | Delinquency status in the allowed set | 19 | Quarantined |
| DQ-A07 | Maturity after first payment | 12 | Quarantined |
| DQ-C04 | Performance record has an origination record | 563 | Quarantined |
| DQ-A06 | Occupancy is P, I or S | 6 | Warning; loaded as owner-occupied |
| DQ-C05 | No gaps in monthly history | 8 | Warning |

The reconciliation controls passed: 374,176 staged rows = 369,830 loaded + 1,737 quarantined + 2,609 out of scope, and USD 127,769,565,174.95 of staged balance is accounted for to the cent.

## Assumptions, gaps, decisions and open questions

Three gaps and three questions are open. Two of the gaps overstate RWA. The third, missing accrued interest, understates EAD by about 0.5%.

| ID | Type | Item | Impact | Owner | Status |
| --- | --- | --- | --- | --- | --- |
| G-01 | Gap | Accrued interest is not supplied for performing loans | EAD understated by up to one month of interest, about 0.5% of balance | Finance | Open |
| G-02 | Gap | Specific provisions are not in the dataset | Conservative: EAD is not reduced; defaulted buy-to-let loans take 150%, not 100% | Finance | Open |
| G-03 | Gap | Mortgage insurance is not recognised as credit protection | Conservative: no relief for insured loans | Credit Risk | Open |
| Q-01 | Question | Does current actual UPB include the deferred, non-interest-bearing balance on modified loans? | If not, EAD and LTV are understated for modified loans | Freddie Mac support | Open |
| Q-02 | Question | Should a modified loan be treated as defaulted, as a distressed restructuring? | Would raise defaulted exposure | Credit Risk | Open |
| Q-03 | Question | Field order follows the user guide glossary (Release 48, October 2026). Confirm against the official file layout workbook | A wrong order would be caught by type checks, not by the column count | Data Office | Open |
| D-01 | Decision | Surrogate numeric key with a cross-reference table | Keeps the engine’s key type; source identifier stays recoverable | Data Office | Decided |
| D-02 | Decision | Investment properties are materially dependent on property cash flows (CRE20.84); second homes are not | Investment loans take the higher risk-weight table | Credit Risk | Decided |
| D-03 | Decision | Delinquency status 3 (90 to 119 days) counts as more than 90 days past due | Conservative for loans exactly 90 days late | Credit Risk | Decided |
| D-04 | Decision | Regulatory property value is the lower of origination value and the value implied by estimated LTV | Applies CRE20.75 downward revisions; never revalues upward | Credit Risk | Decided |
| A-01 | Assumption | No borrower identifier, so each loan is its own counterparty | None: retail aggregation tests do not apply to real estate | Credit Risk | Accepted |
| A-02 | Assumption | All loans are booked in entity US01 | Entity reporting only | Finance | Accepted |
| A-03 | Assumption | Loans, properties and borrower income are all in US dollars | No currency-mismatch multiplier (CRE20.93) | Credit Risk | Accepted |
| A-04 | Assumption | Origination date is one month before first payment date | New-lending month can be out by one | Data Office | Accepted |
| A-05 | Assumption | PD, LGD and grade are illustrative bands from credit score and LTV | Affects only the simulated internal-model RWA | Model Risk | Accepted for the prototype |
| A-06 | Assumption | Property value = original balance / original LTV, with balance rounded to USD 1,000 | A loan near a bucket edge can land one LTV bucket out | Credit Risk | Accepted |

## User acceptance testing

All 20 UAT cases passed on 17 December 2026. Each case is an automated test, so the evidence is regenerated on every run and written to `uat_results.csv`.

The test delivery holds 20,008 loans over 21 months in the Freddie Mac layout. It contains 260 planted defects with a known answer key, and eight golden loans whose RWA can be worked out by hand.

| Case | What it proves | Result |
| --- | --- | --- |
| UAT-01 | A clean delivery loads and control totals reconcile | Pass |
| UAT-02 | A file with an extra column stops the load | Pass |
| UAT-03 | A stale file stops the load | Pass |
| UAT-04 | A late delivery is reported but loads | Pass |
| UAT-05 | Duplicate loans are quarantined, not loaded twice | Pass |
| UAT-06 | Performance records with no origination record are quarantined | Pass |
| UAT-07 | Negative and non-numeric balances, impossible LTVs, unknown codes and bad dates are quarantined | Pass |
| UAT-08 | Not-available codes are stored as missing, never as numbers | Pass |
| UAT-09 | Warnings do not block the load | Pass |
| UAT-10 | Occupancy maps to the right product | Pass |
| UAT-11 | Delinquency status maps to days past due and default | Pass |
| UAT-12 | A loan prepaid in October is absent in November | Pass |
| UAT-13 | Keys are stable and the load can be re-run | Pass |
| UAT-14 | Balance 150,000 on a 300,000 property: LTV 50%, risk weight 20% | Pass |
| UAT-15 | Investment property at LTV 85%: risk weight 60% | Pass |
| UAT-16 | Loans 120 days late or with the property acquired: defaulted, 100% | Pass |
| UAT-17 | Missing LTV: loaded at the 75% fallback | Pass |
| UAT-18 | Property value is revised down (LTV 95%, 50%) but never up (LTV 76%, 30%) | Pass |
| UAT-19 | The mapping covers all 30 target fields and names only real source fields | Pass |
| UAT-20 | All 24 rules ran and were recorded | Pass |

Steps and expected results for each case are in the pack workbook, tab UAT cases.

## Traceability

Every business requirement is covered by at least one UAT case, and every reject or blocker rule that the sample can trigger is exercised by one.

| Requirement | Mapping and design | Data quality rules | UAT cases |
| --- | --- | --- | --- |
| BR-01 RWA from the existing engine | Mapping rows for product, balance, default and property value | - | UAT-14, 15, 16, 17, 18 |
| BR-02 Same identity month to month | `xref_loan` cross-reference (FR-06) | - | UAT-13 |
| BR-03 Stop bad deliveries, quarantine bad records | File checks, quarantine and row disposition (FR-02, 03, 05) | DQ-I01 to I04, DQ-A01, A02, A05, A07, DQ-C04, DQ-T01 | UAT-02 to UAT-09 |
| BR-04 Evidence completeness and accuracy | `control_totals` | DQ-R01, R02, R03 | UAT-01 |
| BR-05 Trace every number | `stm.csv` drives the SQL; each RWA row carries its Basel paragraph | All 24 recorded per load | UAT-19, 20 |

The requirement-by-requirement matrix is in the pack workbook, tab Traceability.

## Risks

| Risk | Likelihood | Effect | Mitigation |
| --- | --- | --- | --- |
| Freddie Mac changes the file layout in a new release | Medium: the layout changed in 2026 | Fields shift position | DQ-I04 stops a file with a different column count; layout is one configuration file; question Q-03 |
| Fields reordered with the same column count | Low | Values land in the wrong field | Type and range rules (DQ-A01 to A07) would fail in bulk; add a rule on not-available rates per field before go-live |
| Derived property value is wrong near a bucket edge | Medium | Risk weight one bucket out on a small share of loans | Accepted (A-06); quantify on real data |
| Provisions feed is delayed | Medium | Defaulted buy-to-let stays at 150% | Conservative; tracked as G-02 |
| Prototype tested only on synthetic data | Certain | Real files may hold defects the sample does not | Run the pipeline on one real quarter before sign-off |

## Sign-off

| Role | Name | Decision | Date |
| --- | --- | --- | --- |
| Head of Credit Risk Reporting |  |  |  |
| Regulatory Policy |  |  |  |
| Chief Data Office |  |  |  |
| Risk Technology |  |  |  |
