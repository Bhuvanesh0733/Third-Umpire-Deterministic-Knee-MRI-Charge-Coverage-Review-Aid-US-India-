"""Generate clearly labelled SIMULATED CLAIM test CSVs for US & India modes.

IMPORTANT:
    Every row generated here is tagged ``data_origin = "simulated_claim"``.
    These are used ONLY to test policy rules, date/deductible/co-pay math, and
    batch throughput. They are NEVER used as price benchmarks.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
US_SIM_CLAIMS_CSV = ROOT_DIR / "data" / "us" / "raw" / "simulated_us_claims.csv"
INDIA_SIM_CLAIMS_CSV = ROOT_DIR / "data" / "india" / "raw" / "simulated_india_claims.csv"


def build_us_simulated_claims(n_claims: int = 18, seed: int = 2027) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    insurers = ["Insurer A", "Insurer B", "Insurer C"]
    hospitals = [
        "Advocate Christ Medical Center",
        "Advocate Illinois Masonic Medical Center",
        "Advocate Lutheran General Hospital",
        "Endeavor Health Evanston Hospital",
        "Swedish Hospital (Endeavor Health)",
        "UI Health (University of Illinois Hospital)",
    ]
    payer_plan = {
        "Insurer A": ("Aetna", "Commercial"),
        "Insurer B": ("Cigna", "Commercial"),
        "Insurer C": ("Blue Cross Blue Shield", "PPO"),
    }
    rows = []
    for i in range(n_claims):
        if i < 3:
            p, pl = payer_plan[insurers[i]]
            rows.append({
                "claim_id": f"SIM-US-{i + 1:04d}",
                "mode": "us",
                "procedure_code": "73721",
                "scheme": insurers[i],
                "hospital": "Advocate Christ Medical Center",
                "setting": "outpatient",
                "charge_type": "facility",
                "payer": p,
                "plan": pl,
                "price": 1200.0,
                "currency": "USD",
                "policy_start_date": "2026-01-01",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 250.0,
                "copay_percent": 20.0,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "rider_opd_cover": True,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 4,
                "formal_pt_completed": "" if i == 2 else False,
                "clinical_reevaluation_done": False,
                "arthroscopy_already_planned": False,
                "data_origin": "simulated_claim",
            })
        else:
            ins = str(rng.choice(insurers))
            p, pl = payer_plan[ins]
            rows.append({
                "claim_id": f"SIM-US-{i + 1:04d}",
                "mode": "us",
                "procedure_code": "73721",
                "scheme": ins,
                "hospital": str(rng.choice(hospitals)),
                "setting": "outpatient",
                "charge_type": "facility",
                "payer": p,
                "plan": pl,
                "price": float(round(rng.uniform(500, 2100), 0)),
                "currency": "USD",
                "policy_start_date": str(rng.choice(["2026-01-01", "2026-11-01"])),
                "scan_date": "2026-11-20",
                "waiting_period_days": int(rng.choice([0, 30, 90])),
                "deductible_remaining": "" if rng.random() < 0.08 else float(rng.choice([0, 200, 500])),
                "copay_percent": "" if rng.random() < 0.08 else float(rng.choice([0, 10, 20])),
                "rider_prior_auth_waiver": bool(rng.random() < 0.1),
                "rider_no_waiting_period": bool(rng.random() < 0.2),
                "rider_copay_waiver": bool(rng.random() < 0.1),
                "rider_opd_cover": True,
                "checklist_clinical_indication": bool(rng.random() < 0.94),
                "checklist_prescription_or_order": bool(rng.random() < 0.92),
                "checklist_prior_xray": "" if rng.random() < 0.08 else bool(rng.random() < 0.85),
                "checklist_red_flag_exception": bool(rng.random() < 0.18),
                "weeks_conservative_therapy": int(rng.choice([0, 2, 3, 4, 6, 8])),
                "formal_pt_completed": "" if rng.random() < 0.1 else bool(rng.random() < 0.6),
                "clinical_reevaluation_done": "" if rng.random() < 0.1 else bool(rng.random() < 0.6),
                "arthroscopy_already_planned": bool(rng.random() < 0.05),
                "data_origin": "simulated_claim",
            })
    return pd.DataFrame(rows)


def build_india_simulated_claims(n_claims: int = 18, seed: int = 2027) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    schemes = ["CGHS", "CMCHIS (Tamil Nadu)", "Retail Health (IRDAI)"]
    hospitals = [
        ("PSG Hospitals", "NABH"),
        ("KG Hospital", "NABH"),
        ("KMCH (Kovai Medical Center and Hospital)", "NABH"),
        ("Ganga Hospital", "NABH"),
        ("Shanthi Social Services Medical Centre", "Non-NABH"),
    ]
    rows = []
    for i in range(n_claims):
        if i < 3:
            rows.append({
                "claim_id": f"SIM-IN-{i + 1:04d}",
                "mode": "india",
                "procedure_code": "RI106",
                "scheme": schemes[i],
                "hospital": "PSG Hospitals",
                "accreditation": "NABH",
                "price": 2950.0,
                "currency": "INR",
                "policy_start_date": "2026-01-15",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 0.0,
                "copay_percent": 10.0,
                "rider_opd_cover": "" if i == 2 else False,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "hospitalization_linked": False,
                "within_pre_post_window": False,
                "inpatient_package_approved": False,
                "data_origin": "simulated_claim",
            })
        else:
            hosp, acc = hospitals[int(rng.integers(0, len(hospitals)))]
            sc = str(rng.choice(schemes))
            rows.append({
                "claim_id": f"SIM-IN-{i + 1:04d}",
                "mode": "india",
                "procedure_code": str(rng.choice(["RI106", "RI108"], p=[0.85, 0.15])),
                "scheme": sc,
                "hospital": hosp,
                "accreditation": acc,
                "price": float(round(rng.uniform(2200, 8800), 0)),
                "currency": "INR",
                "policy_start_date": str(rng.choice(["2026-01-01", "2026-11-05"])),
                "scan_date": "2026-11-20",
                "waiting_period_days": int(rng.choice([0, 30, 90])),
                "deductible_remaining": "" if rng.random() < 0.08 else float(rng.choice([0, 500, 1000])),
                "copay_percent": "" if rng.random() < 0.08 else float(rng.choice([0, 10, 20])),
                "rider_opd_cover": "" if rng.random() < 0.08 else bool(rng.random() < 0.3),
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": bool(rng.random() < 0.2),
                "rider_copay_waiver": bool(rng.random() < 0.1),
                "checklist_clinical_indication": bool(rng.random() < 0.94),
                "checklist_prescription_or_order": bool(rng.random() < 0.92),
                "checklist_prior_xray": "" if rng.random() < 0.08 else bool(rng.random() < 0.8),
                "checklist_red_flag_exception": bool(rng.random() < 0.15),
                "hospitalization_linked": bool(rng.random() < 0.45),
                "within_pre_post_window": bool(rng.random() < 0.75),
                "inpatient_package_approved": bool(rng.random() < 0.35),
                "data_origin": "simulated_claim",
            })
    return pd.DataFrame(rows)


def main() -> None:
    US_SIM_CLAIMS_CSV.parent.mkdir(parents=True, exist_ok=True)
    INDIA_SIM_CLAIMS_CSV.parent.mkdir(parents=True, exist_ok=True)
    build_us_simulated_claims(18).to_csv(US_SIM_CLAIMS_CSV, index=False)
    build_india_simulated_claims(18).to_csv(INDIA_SIM_CLAIMS_CSV, index=False)
    print(f"Wrote simulated test claims: {US_SIM_CLAIMS_CSV}, {INDIA_SIM_CLAIMS_CSV}")


if __name__ == "__main__":
    main()
