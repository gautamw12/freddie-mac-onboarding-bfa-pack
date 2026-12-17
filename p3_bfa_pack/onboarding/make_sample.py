"""Write a synthetic delivery in the Freddie Mac file layout, with known defects planted.

Freddie Mac's real files need a registered account and may not be redistributed, so
the repository ships this generator instead. The output has the same shape as a real
delivery (pipe-delimited, no header, one origination file and one performance file),
so the pipeline will accept real files unchanged.

It also writes planted_defects.csv, the list of defects the UAT cases expect the data
quality rules to catch, and eight "golden" loans with hand-calculable outcomes.

Usage: python -m p3_bfa_pack.onboarding.make_sample
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from common.config import DATA, SEED
from p3_bfa_pack.onboarding.pipeline import LAYOUT

OUT_DIR = DATA / "freddie_sample"
N_LOANS = 20_000
MONTHS = pd.period_range("2025-03", "2026-11", freq="M")
STATES = ["CA", "TX", "FL", "NY", "IL", "PA", "OH", "GA", "NC", "MI", "WA", "AZ", "CO", "VA", "NJ"]

# id suffix -> (occupancy, original_upb, original_ltv, final_upb, final_status, final_eltv, zero_balance_month)
GOLDEN = {
    "F25Q19000001": ("P", 240000, 80, 150000.00, "0", 50, None),    # LTV 50%  -> 20%
    "F25Q19000002": ("I", 270000, 90, 255000.00, "0", 85, None),    # investment, LTV 85% -> 60%
    "F25Q19000003": ("P", 240000, 80, 200000.00, "4", 67, None),    # 120+ days late -> defaulted -> 100%
    "F25Q19000004": ("P", 200000, 999, 180000.00, "0", 999, None),  # no LTV -> fallback 75%
    "F25Q19000005": ("P", 240000, 80, 0.00, "0", 999, "2026-10"),   # prepaid in October -> out of scope
    "F25Q19000006": ("P", 225000, 75, 120000.00, "RA", 40, None),   # property acquired -> defaulted -> 100%
    "F25Q19000007": ("P", 240000, 80, 228000.00, "0", 95, None),    # value fell: 228k/0.95 = 240k -> LTV 95% -> 50%
    "F25Q19000008": ("P", 240000, 80, 228000.00, "0", 60, None),    # value rose: capped at origination 300k -> 76% -> 30%
}


def main() -> None:
    rng = np.random.default_rng(SEED + 3)
    n = N_LOANS
    ids = np.array([f"F25Q1{1000000 + i:07d}" for i in range(n)])
    first_pay = rng.choice(pd.period_range("2025-03", "2025-05", freq="M"), n)
    term = rng.choice([360, 240, 180], n, p=[.8, .08, .12])
    oltv = np.clip(rng.normal(76, 14, n), 30, 97).round().astype(int)
    oupb = (rng.lognormal(np.log(310e3), 0.5, n).clip(50e3, 1.2e6) / 1000).round() * 1000
    rate = np.clip(rng.normal(6.6, 0.45, n), 5.0, 8.5).round(3)
    occ = rng.choice(["P", "I", "S"], n, p=[.88, .08, .04])
    orig = pd.DataFrame({
        "credit_score": np.clip(rng.normal(748, 45, n), 520, 832).round().astype(int).astype(str),
        "first_payment_date": [p.strftime("%Y%m") for p in first_pay],
        "first_time_homebuyer_flag": rng.choice(["Y", "N"], n, p=[.3, .7]),
        "maturity_date": [(p + int(t) - 1).strftime("%Y%m") for p, t in zip(first_pay, term)],
        "msa": rng.choice(["", "31084", "19124", "35614", "16984"], n),
        "mi_pct": np.where(oltv > 80, rng.choice([12, 25, 30], n), 0).astype(str),
        "number_of_units": "1", "occupancy_status": occ,
        "original_cltv": oltv.astype(str), "original_dti": rng.integers(18, 50, n).astype(str),
        "original_upb": oupb.astype(int).astype(str), "original_ltv": oltv.astype(str),
        "original_interest_rate": rate.astype(str), "channel": rng.choice(["R", "B", "C"], n),
        "prepayment_penalty_flag": "N", "amortization_type": "FRM", "property_state": rng.choice(STATES, n),
        "property_type": rng.choice(["SF", "PU", "CO"], n, p=[.65, .22, .13]),
        "postal_code": (rng.integers(100, 999, n) * 100).astype(str), "loan_sequence_number": ids,
        "loan_purpose": rng.choice(["P", "C", "N"], n, p=[.7, .15, .15]), "original_loan_term": term.astype(str),
        "number_of_borrowers": rng.choice(["1", "2"], n), "seller_name": "OTHER", "super_conforming_flag": "",
        "pre_harp_loan_sequence_number": "", "special_eligibility_program": "9", "harp_indicator": "",
        "property_valuation_method": rng.choice(["1", "2"], n), "interest_only_indicator": "N",
        "vantage_score": "9999",
    })
    orig = orig[[f["name"] for f in LAYOUT["origination"]["fields"]]]

    # ---- monthly performance ------------------------------------------------------
    hpi_state = dict(zip(STATES, rng.normal(0.002, 0.004, len(STATES))))     # monthly house-price drift by state
    drift = orig["property_state"].map(hpi_state).to_numpy()
    value0 = oupb / oltv * 100
    upb = oupb.copy(); status = np.zeros(n, dtype=int); alive = np.ones(n, dtype=bool)
    i = rate / 1200
    frames = []
    for k, m in enumerate(MONTHS):
        started = np.array([p <= m for p in first_pay])
        age = np.array([(m - p).n for p in first_pay]) + 1
        rem = np.maximum(term - age, 1)
        act = alive & started
        pay = act & (status == 0)
        upb = np.where(pay, np.maximum(upb - upb * i / ((1 + i) ** (rem + 1) - 1), 0), upb)
        r = rng.random(n)
        status = np.where(act, np.where(status == 0, (r < 0.006).astype(int),
                                        np.where(r < 0.35, 0, np.minimum(status + 1, 12))), status)
        prepay = act & (status == 0) & (rng.random(n) < 0.007)
        eltv = np.clip((upb / (value0 * (1 + drift) ** (k + 1)) * 100).round(), 1, 998).astype(int)
        f = pd.DataFrame({
            "loan_sequence_number": ids, "monthly_reporting_period": m.strftime("%Y%m"),
            "current_actual_upb": np.where(prepay, 0.0, upb).round(2),
            "current_loan_delinquency_status": status.astype(str), "loan_age": age.astype(str),
            "remaining_months_to_maturity": rem.astype(str), "zero_balance_code": np.where(prepay, "01", ""),
            "zero_balance_effective_date": np.where(prepay, m.strftime("%Y%m"), ""),
            "current_interest_rate": rate.astype(str), "current_non_interest_bearing_upb": "0",
            "estimated_ltv": np.where(prepay, "999", eltv.astype(str)),
            "current_interest_bearing_upb": np.where(prepay, 0.0, upb).round(2),
            "mi_cancellation_indicator": "7", "servicer_name": "OTHER",
        })[act]
        frames.append(f)
        alive &= ~prepay
    perf = pd.concat(frames, ignore_index=True)
    perf["current_actual_upb"] = perf["current_actual_upb"].map("{:.2f}".format)
    perf["current_interest_bearing_upb"] = perf["current_interest_bearing_upb"].map("{:.2f}".format)

    # ---- golden loans: fixed, hand-calculable -----------------------------------------
    g_orig, g_perf = [], []
    for gid, (g_occ, g_oupb, g_oltv, g_upb, g_status, g_eltv, g_zb) in GOLDEN.items():
        row = orig.iloc[0].copy()
        row.update({"loan_sequence_number": gid, "occupancy_status": g_occ, "original_upb": str(g_oupb),
                    "original_ltv": str(g_oltv), "original_cltv": str(g_oltv), "credit_score": "760",
                    "first_payment_date": "202503", "maturity_date": "205502", "original_loan_term": "360",
                    "property_state": "TX", "original_interest_rate": "6.500", "mi_pct": "0"})
        g_orig.append(row)
        for k, m in enumerate(MONTHS):
            last = k == len(MONTHS) - 1
            zb = g_zb is not None and m.strftime("%Y-%m") == g_zb
            if g_zb is not None and m.strftime("%Y-%m") > g_zb:
                continue
            bal = 0.0 if zb else (g_upb if (last or g_zb) else round(g_oupb - (g_oupb - g_upb) * k / (len(MONTHS) - 1), 2))
            g_perf.append({"loan_sequence_number": gid, "monthly_reporting_period": m.strftime("%Y%m"),
                           "current_actual_upb": f"{bal:.2f}",
                           "current_loan_delinquency_status": g_status if last else "0",
                           "loan_age": str(k + 1), "remaining_months_to_maturity": str(360 - k - 1),
                           "zero_balance_code": "01" if zb else "", "zero_balance_effective_date": m.strftime("%Y%m") if zb else "",
                           "current_interest_rate": "6.5", "current_non_interest_bearing_upb": "0",
                           "estimated_ltv": str(g_eltv) if last else "999",
                           "current_interest_bearing_upb": f"{bal:.2f}", "mi_cancellation_indicator": "7", "servicer_name": "OTHER"})
    orig = pd.concat([orig, pd.DataFrame(g_orig)], ignore_index=True)
    perf = pd.concat([perf, pd.DataFrame(g_perf)], ignore_index=True)
    perf = perf.reindex(columns=[f["name"] for f in LAYOUT["performance"]["fields"]]).fillna("")

    # ---- plant defects on ordinary loans ----------------------------------------------
    planted = []
    pool = iter(rng.permutation(n))

    def take(k):
        return ids[[next(pool) for _ in range(k)]]

    def note(rule, loans, period=""):
        planted.extend({"rule_id": rule, "loan_sequence_number": x, "monthly_reporting_period": period} for x in loans)

    last = MONTHS[-1].strftime("%Y%m")
    t = take(25); orig = pd.concat([orig, orig[orig.loan_sequence_number.isin(t)]], ignore_index=True); note("DQ-I01", t)
    t = take(40); d = perf[perf.loan_sequence_number.isin(t) & (perf.monthly_reporting_period == last)]
    perf = pd.concat([perf, d], ignore_index=True); note("DQ-I02", d.loan_sequence_number, last)
    t = take(8); bad = {x: "X" + x[1:] for x in t}
    orig["loan_sequence_number"] = orig.loan_sequence_number.replace(bad); perf["loan_sequence_number"] = perf.loan_sequence_number.replace(bad)
    note("DQ-I03", bad.values())
    t = take(15); m_ = perf.loan_sequence_number.isin(t) & (perf.monthly_reporting_period == last)
    hit = perf.loc[m_, "loan_sequence_number"]; perf.loc[m_, "current_actual_upb"] = "-1500.00"; note("DQ-A01", hit, last)
    t = take(10); m_ = perf.loan_sequence_number.isin(t) & (perf.monthly_reporting_period == last)
    hit = perf.loc[m_, "loan_sequence_number"]; perf.loc[m_, "current_actual_upb"] = "ABC"; note("DQ-A01", hit, last)
    t = take(12); orig.loc[orig.loan_sequence_number.isin(t), "original_ltv"] = "350"; note("DQ-A02", t)
    t = take(20); m_ = perf.loan_sequence_number.isin(t) & (perf.monthly_reporting_period == last)
    hit = perf.loc[m_, "loan_sequence_number"]; perf.loc[m_, "current_loan_delinquency_status"] = "ZZ"; note("DQ-A05", hit, last)
    t = take(12); orig.loc[orig.loan_sequence_number.isin(t), "maturity_date"] = "202401"; note("DQ-A07", t)
    t = take(30); orig = orig[~orig.loan_sequence_number.isin(t)]; note("DQ-C04", t)
    t = take(50); orig.loc[orig.loan_sequence_number.isin(t), "credit_score"] = "9999"; note("DQ-C06", t)
    t = take(35); orig.loc[orig.loan_sequence_number.isin(t), "original_ltv"] = "999"; note("DQ-C07", t)
    t = take(10); perf = perf[~(perf.loan_sequence_number.isin(t) & (perf.monthly_reporting_period == "202606"))]; note("DQ-C05", t, "202607")
    t = take(6); orig.loc[orig.loan_sequence_number.isin(t), "occupancy_status"] = "9"; note("DQ-A06", t)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    orig.to_csv(OUT_DIR / "orig_2025Q1.txt", sep="|", header=False, index=False)
    perf.to_csv(OUT_DIR / "perf_2025Q1.txt", sep="|", header=False, index=False)
    pd.DataFrame(planted).to_csv(OUT_DIR / "planted_defects.csv", index=False)
    print(f"origination rows {len(orig):,}; performance rows {len(perf):,}; planted defects {len(planted):,}")


if __name__ == "__main__":
    main()
