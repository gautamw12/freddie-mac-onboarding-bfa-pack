# Data lineage: Freddie Mac feed to risk-weighted assets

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
