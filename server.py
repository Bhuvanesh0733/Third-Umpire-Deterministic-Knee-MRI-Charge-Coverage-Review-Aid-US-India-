"""FastAPI backend for Third Umpire — Isolated US (Main Demo) & India (Extension) Modes.

Guarantees:
- US (USD, hospital MRF prices) and India (INR, Coimbatore extension) never mix
  prices, currencies, hospitals, or rules.
- Every price row carries hospital, amount, currency, source, date_collected, status.
  Unverified rows are kept visible in audit tables and excluded from verdicts.
- Zero invented prices. Missing US MRF CSV is reported with exact required columns.
- Zero live LLM or geocoding calls. Review aid only — cannot approve claims.
"""

from __future__ import annotations

import io
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal

import pandas as pd
import plotly
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from scripts.generate_claims import (
    INDIA_SIM_CLAIMS_CSV,
    US_SIM_CLAIMS_CSV,
    build_india_simulated_claims,
    build_us_simulated_claims,
)
from scripts.prepare_data import INDIA_SCHEMA_COLS, US_SCHEMA_COLS
from src.data_store import MarketStore
from src.home_and_away import build_home_and_away, serialize_home_and_away
from src.rules_engine import load_policies
from src.verdict import (
    REVIEW_AID_DISCLAIMER,
    ClaimDecision,
    VerdictConfig,
    compare_schemes,
    evaluate_batch,
    evaluate_claim,
)

ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"

app = FastAPI(title="Third Umpire — Review Aid (US & India)", version="3.0.0")
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

ModeType = Literal["us", "india"]

_stores: dict[str, MarketStore] = {
    "us": MarketStore("us"),
    "india": MarketStore("india"),
}
_policies: dict[str, dict[str, dict[str, Any]]] = {
    "us": load_policies("us"),
    "india": load_policies("india"),
}

PROCEDURES: dict[str, list[dict[str, str]]] = {
    "us": [
        {"code": "73721", "label": "CPT 73721 — Knee MRI without contrast"},
    ],
    "india": [
        {"code": "RI106", "label": "RI106 — MRI Knee single joint (w/o contrast)"},
        {"code": "RI108", "label": "RI108 — MRI Knees both joints (w/o contrast)"},
    ],
}

# All preset claims are explicitly tagged data_origin = "simulated_claim".
PRESETS: dict[str, list[dict[str, Any]]] = {
    "us": [
        {
            "id": "us_three_way_split",
            "label": "3-Way Insurer Split (simulated claim)",
            "subtitle": "Advocate Christ · 4 wks therapy, PT unknown, $1,200, ded. $250, 20% co-pay",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "73721",
                "scheme": "Insurer A",
                "hospital": "Advocate Christ Medical Center",
                "setting": "outpatient",
                "charge_type": "facility",
                "price": 1200,
                "age": 48,
                "policy_start_date": "2026-01-01",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 250,
                "copay_percent": 20,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 4,
                "formal_pt_completed": None,
                "clinical_reevaluation_done": False,
                "arthroscopy_already_planned": False,
            },
        },
        {
            "id": "us_waiting_period_fail",
            "label": "Waiting Period Not Met (simulated claim)",
            "subtitle": "Endeavor Evanston · Scan 15 days after policy start vs 30-day wait",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "73721",
                "scheme": "Insurer A",
                "hospital": "Endeavor Health Evanston Hospital",
                "setting": "outpatient",
                "charge_type": "facility",
                "price": 1400,
                "age": 39,
                "policy_start_date": "2026-11-01",
                "scan_date": "2026-11-16",
                "waiting_period_days": 30,
                "deductible_remaining": 100,
                "copay_percent": 15,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 6,
                "formal_pt_completed": True,
                "clinical_reevaluation_done": True,
                "arthroscopy_already_planned": False,
            },
        },
        {
            "id": "us_missing_benefits",
            "label": "Missing Deductible & Co-pay (simulated claim)",
            "subtitle": "Swedish Hospital · Missing inputs -> Umpire's Call",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "73721",
                "scheme": "Insurer B",
                "hospital": "Swedish Hospital (Endeavor Health)",
                "setting": "outpatient",
                "charge_type": "facility",
                "price": 1500,
                "age": 51,
                "policy_start_date": "2026-01-01",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": None,
                "copay_percent": None,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 8,
                "formal_pt_completed": True,
                "clinical_reevaluation_done": True,
                "arthroscopy_already_planned": False,
            },
        },
        {
            "id": "us_employer_riders",
            "label": "Employer Riders Active (simulated claim)",
            "subtitle": "UI Health · Prior-auth, waiting period & co-pay waived by rider",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "73721",
                "scheme": "Insurer C",
                "hospital": "UI Health (University of Illinois Hospital)",
                "setting": "outpatient",
                "charge_type": "facility",
                "price": 1800,
                "age": 34,
                "policy_start_date": "2026-11-10",
                "scan_date": "2026-11-15",
                "waiting_period_days": 90,
                "deductible_remaining": 0,
                "copay_percent": 20,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": True,
                "rider_no_waiting_period": True,
                "rider_copay_waiver": True,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 0,
                "formal_pt_completed": False,
                "clinical_reevaluation_done": False,
                "arthroscopy_already_planned": False,
            },
        },
        {
            "id": "us_no_data_inpatient",
            "label": "No Data Slice — Inpatient (simulated claim)",
            "subtitle": "Demonstrates 'Price not assessed: no data' & hidden empty map",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "73721",
                "scheme": "Insurer A",
                "hospital": "Advocate Christ Medical Center",
                "setting": "inpatient",
                "charge_type": "facility",
                "price": 1200,
                "age": 48,
                "policy_start_date": "2026-01-01",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 250,
                "copay_percent": 20,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "weeks_conservative_therapy": 4,
                "formal_pt_completed": True,
                "clinical_reevaluation_done": True,
                "arthroscopy_already_planned": False,
            },
        },
    ],
    "india": [
        {
            "id": "in_above_cghs",
            "label": "Above CGHS Ref — Not Flagged (simulated claim)",
            "subtitle": "₹5,400 vs CGHS NABH ₹3,000 (+80%) -> Umpire's Call",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "RI106",
                "scheme": "CGHS",
                "hospital": "KMCH (Kovai Medical Center and Hospital)",
                "accreditation": "NABH",
                "price": 5400,
                "age": 44,
                "policy_start_date": "2026-01-15",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 0,
                "copay_percent": 10,
                "rider_opd_cover": False,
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
            },
        },
        {
            "id": "in_three_way_split",
            "label": "3-Way Scheme Split (simulated claim)",
            "subtitle": "₹2,950 OPD scan, OPD rider unknown",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "RI106",
                "scheme": "CGHS",
                "hospital": "PSG Hospitals",
                "accreditation": "NABH",
                "price": 2950,
                "age": 42,
                "policy_start_date": "2026-01-15",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 0,
                "copay_percent": 0,
                "rider_opd_cover": None,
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
            },
        },
        {
            "id": "in_non_nabh",
            "label": "Non-NABH vs CGHS Ref (simulated claim)",
            "subtitle": "₹2,550 Non-NABH (at CGHS ₹2,550 ref -> Fair)",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "RI106",
                "scheme": "CGHS",
                "hospital": "Shanthi Social Services Medical Centre",
                "accreditation": "Non-NABH",
                "price": 2550,
                "age": 37,
                "policy_start_date": "2026-02-01",
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 0,
                "copay_percent": 0,
                "rider_opd_cover": False,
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
            },
        },
        {
            "id": "in_waiting_period_missing",
            "label": "Missing Waiting Period Info (simulated claim)",
            "subtitle": "Policy start date blank -> Umpire's Call",
            "claim": {
                "data_origin": "simulated_claim",
                "procedure_code": "RI106",
                "scheme": "Retail Health (IRDAI)",
                "hospital": "Ganga Hospital",
                "accreditation": "NABH",
                "price": 2900,
                "age": 49,
                "policy_start_date": None,
                "scan_date": "2026-11-15",
                "waiting_period_days": 30,
                "deductible_remaining": 500,
                "copay_percent": 10,
                "rider_opd_cover": True,
                "rider_prior_auth_waiver": False,
                "rider_no_waiting_period": False,
                "rider_copay_waiver": False,
                "checklist_clinical_indication": True,
                "checklist_prescription_or_order": True,
                "checklist_prior_xray": True,
                "checklist_red_flag_exception": False,
                "hospitalization_linked": True,
                "within_pre_post_window": True,
                "inpatient_package_approved": True,
            },
        },
    ],
}

CRITERIA_MATRIX: dict[str, list[dict[str, Any]]] = {
    "us": [
        {"criterion": "Procedure code", "Insurer A": "CPT 73721", "Insurer B": "CPT 73721", "Insurer C": "CPT 73721", "differs": False},
        {"criterion": "Medical checklist (indication & X-ray)", "Insurer A": "Required", "Insurer B": "Required", "Insurer C": "Required", "differs": False},
        {"criterion": "Conservative therapy weeks", "Insurer A": "≥ 3 weeks (A-04)", "Insurer B": "≥ 6 weeks (B-04)", "Insurer C": "≥ 4 weeks (C-04)", "differs": True},
        {"criterion": "Structured PT / exercise", "Insurer A": "Optional", "Insurer B": "Optional", "Insurer C": "Required (C-05)", "differs": True},
        {"criterion": "Post-therapy clinical re-eval", "Insurer A": "Not separate rule", "Insurer B": "Required (B-05)", "Insurer C": "Not separate rule", "differs": True},
        {"criterion": "Arthroscopy-planned exclusion", "Insurer A": "Excluded (A-05)", "Insurer B": "Not modeled", "Insurer C": "Not modeled", "differs": True},
        {"criterion": "Waiting period (illustrative)", "Insurer A": "POL-WAIT (illustrative)", "Insurer B": "POL-WAIT (illustrative)", "Insurer C": "POL-WAIT (illustrative)", "differs": False},
    ],
    "india": [
        {"criterion": "Procedure codes", "CGHS": "RI106 / RI108", "CMCHIS (Tamil Nadu)": "RI106 / RI108", "Retail Health (IRDAI)": "RI106 / RI108", "differs": False},
        {"criterion": "Medical checklist (indication & order)", "CGHS": "Required (emerg. waives order)", "CMCHIS (Tamil Nadu)": "Required", "Retail Health (IRDAI)": "Required", "differs": True},
        {"criterion": "Prior plain X-ray", "CGHS": "Recommended (CGHS-04, illustrative)", "CMCHIS (Tamil Nadu)": "Not separate rule", "Retail Health (IRDAI)": "Not separate rule", "differs": True},
        {"criterion": "Standalone OPD MRI", "CGHS": "Allowed w/ referral", "CMCHIS (Tamil Nadu)": "Excluded (inpatient pkg)", "Retail Health (IRDAI)": "Excluded unless OPD rider", "differs": True},
        {"criterion": "30d pre / 60d post window", "CGHS": "Not applicable", "CMCHIS (Tamil Nadu)": "Inpatient linkage", "Retail Health (IRDAI)": "Required unless OPD rider", "differs": True},
        {"criterion": "Waiting period (illustrative)", "CGHS": "POL-WAIT (illustrative)", "CMCHIS (Tamil Nadu)": "POL-WAIT (illustrative)", "Retail Health (IRDAI)": "POL-WAIT (illustrative)", "differs": False},
    ],
}


# ---------------------------------------------------------------------------
# Request models & serializers
# ---------------------------------------------------------------------------
class CutoffsModel(BaseModel):
    warn_percentile: float = Field(default=75.0, gt=0, lt=100)
    flag_percentile: float = Field(default=90.0, gt=0, lt=100)
    min_prices: int = Field(default=8, ge=3, le=50)


class ReviewRequest(BaseModel):
    mode: ModeType = "us"
    claim: dict[str, Any]
    cutoffs: CutoffsModel = Field(default_factory=CutoffsModel)


class BatchPresetRequest(BaseModel):
    mode: ModeType = "us"
    source: Literal["curated", "1000", "10000"] = "curated"
    cutoffs: CutoffsModel = Field(default_factory=CutoffsModel)


def _get_mode_resources(mode: str) -> tuple[MarketStore, dict[str, dict[str, Any]]]:
    if mode not in _stores:
        raise HTTPException(status_code=400, detail=f"Unsupported mode: {mode!r}")
    return _stores[mode], _policies[mode]


def _make_config(cutoffs: CutoffsModel) -> VerdictConfig:
    try:
        return VerdictConfig(
            warn_percentile=cutoffs.warn_percentile,
            flag_percentile=cutoffs.flag_percentile,
            min_prices=cutoffs.min_prices,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_decision(d: ClaimDecision) -> dict[str, Any]:
    bm = d.price.benchmark
    return {
        "mode": d.mode,
        "currency": d.currency,
        "scheme": d.scheme,
        "verdict": d.verdict,
        "coverage_label": d.coverage_label,
        "price_label": d.price_label,
        "verdict_reason": d.verdict_reason,
        "missing_items": d.missing_items,
        "disclaimer": d.disclaimer,
        "reasons": d.reasons,
        "coverage": {
            "status": d.coverage.status,
            "summary": d.coverage.summary,
            "missing_fields": d.coverage.missing_fields,
            "checklist_answered": d.coverage.checklist_answered,
            "checklist_total": d.coverage.checklist_total,
            "cost_share": asdict(d.coverage.cost_share),
            "rules": [asdict(r) for r in d.coverage.rule_results],
        },
        "price": {
            "claim_price": d.price.claim_price,
            "currency": d.price.currency,
            "position": d.price.position,
            "percentile_rank": d.price.percentile_rank,
            "delta_amount": d.price.delta_amount,
            "delta_percent": d.price.delta_percent,
            "explanation": d.price.explanation,
            "peer_rows": d.price.peer_rows,
            "benchmark": {
                "mode": bm.mode,
                "currency": bm.currency,
                "method": bm.method,
                "procedure_code": bm.procedure_code,
                "peer_count": bm.peer_count,
                "unverified_excluded_count": bm.unverified_excluded_count,
                "min_prices_required": bm.min_prices_required,
                "sufficient_data": bm.sufficient_data,
                "warn_percentile": bm.warn_percentile,
                "flag_percentile": bm.flag_percentile,
                "median_price": bm.median_price,
                "p_warn": bm.p_warn,
                "p_flag": bm.p_flag,
                "reference_rate": bm.reference_rate,
                "reference_label": bm.reference_label,
                "reference_source": bm.reference_source,
                "reference_date": bm.reference_date,
                "non_cap_note": bm.non_cap_note,
                "source_summary": bm.source_summary,
                "date_range": bm.date_range,
            },
        },
    }


def _serialize_batch(res) -> dict[str, Any]:
    clean = res.results_df.where(pd.notna(res.results_df), None)
    return {
        "mode": res.mode,
        "currency": res.currency,
        "total_claims": res.total_claims,
        "total_ms": round(res.total_seconds * 1000.0, 2),
        "store_load_ms": round(res.store_load_seconds * 1000.0, 2),
        "rules_load_ms": round(res.rules_load_seconds * 1000.0, 2),
        "evaluation_ms": round(res.evaluation_seconds * 1000.0, 2),
        "claims_per_second": round(res.claims_per_second, 1),
        "ms_per_claim": round(res.ms_per_claim, 4),
        "verdict_counts": res.verdict_counts,
        "scheme_verdict_counts": res.scheme_verdict_counts.to_dict(orient="records"),
        "errors": res.errors[:20],
        "error_count": len(res.errors),
        "rows": clean.head(500).to_dict(orient="records"),
        "truncated": len(clean) > 500,
        "csv": clean.to_csv(index=False) if len(clean) <= 10000 else None,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/vendor/plotly.min.js")
def serve_plotly_js() -> FileResponse:
    public_js = ROOT_DIR / "public" / "vendor" / "plotly.min.js"
    if public_js.exists():
        return FileResponse(public_js, media_type="application/javascript")
    js_path = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
    if not js_path.exists():
        raise HTTPException(status_code=404, detail="Local plotly.min.js not found")
    return FileResponse(js_path, media_type="application/javascript")


@app.get("/api/meta")
def get_meta(mode: Annotated[ModeType, Query()] = "us") -> dict[str, Any]:
    store, policies = _get_mode_resources(mode)
    first_pol = next(iter(policies.values()))
    payer_key = first_pol.get("price_payer") or first_pol.get("scheme")
    plans = store.list_plans(payer=payer_key) if mode == "us" else []
    return {
        "mode": mode,
        "currency": store.currency,
        "disclaimer": REVIEW_AID_DISCLAIMER,
        "schemes": list(policies.keys()),
        "procedures": PROCEDURES[mode],
        "plans": plans,
        "hospitals": store.load_hospitals_df().to_dict(orient="records"),
        "presets": PRESETS[mode],
        "store_summary": store.get_summary(),
        "policies": policies,
        "criteria_matrix": CRITERIA_MATRIX[mode],
        "required_price_columns": US_SCHEMA_COLS if mode == "us" else INDIA_SCHEMA_COLS,
    }


@app.post("/api/review")
def review_claim(req: ReviewRequest) -> dict[str, Any]:
    store, policies = _get_mode_resources(req.mode)
    cfg = _make_config(req.cutoffs)
    try:
        decision = evaluate_claim(req.claim, policies=policies, store=store, config=cfg)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _serialize_decision(decision)


@app.post("/api/switch")
def switch_scheme(req: ReviewRequest) -> dict[str, Any]:
    store, policies = _get_mode_resources(req.mode)
    cfg = _make_config(req.cutoffs)
    sw = compare_schemes(req.claim, policies=policies, store=store, config=cfg)

    track_fields = (
        [
            ("waiting_period_days", "Waiting period & dates"),
            ("checklist_clinical_indication", "Checklist: clinical indication"),
            ("checklist_prior_xray", "Checklist: plain X-ray"),
            ("weeks_conservative_therapy", "Conservative therapy weeks"),
            ("formal_pt_completed", "Structured PT"),
            ("clinical_reevaluation_done", "Clinical re-evaluation"),
            ("arthroscopy_already_planned", "Arthroscopy planned exclusion"),
        ]
        if req.mode == "us"
        else [
            ("waiting_period_days", "Waiting period & dates"),
            ("checklist_clinical_indication", "Checklist: clinical indication"),
            ("checklist_prescription_or_order", "Checklist: written prescription"),
            ("checklist_prior_xray", "Checklist: plain X-ray"),
            ("hospitalization_linked", "24+ hr hospitalization / OPD"),
            ("within_pre_post_window", "30d pre / 60d post window"),
        ]
    )
    diff_rows = []
    for f_key, label in track_fields:
        row: dict[str, Any] = {"criterion": label, "values": {}, "changed": False}
        statuses = set()
        for scheme, d in sw.decisions.items():
            matched = [r for r in d.coverage.rule_results if r.field == f_key]
            if matched:
                r = matched[0]
                statuses.add(r.status)
                row["values"][scheme] = {"status": r.status, "text": r.status.replace("_", " ")}
            else:
                statuses.add("NOT_REQUIRED")
                row["values"][scheme] = {"status": "NOT_REQUIRED", "text": "Not required"}
        row["changed"] = len(statuses) > 1
        diff_rows.append(row)

    return {
        "mode": req.mode,
        "disclaimer": REVIEW_AID_DISCLAIMER,
        "decisions": {k: _serialize_decision(v) for k, v in sw.decisions.items()},
        "verdict_differs": sw.verdict_differs,
        "coverage_differs": sw.coverage_differs,
        "unique_verdicts": sw.unique_verdicts,
        "diff_rows": diff_rows,
    }


@app.post("/api/home-and-away")
def home_and_away(req: ReviewRequest) -> dict[str, Any]:
    store, policies = _get_mode_resources(req.mode)
    cfg = _make_config(req.cutoffs)
    try:
        res = build_home_and_away(req.claim, policies=policies, store=store, config=cfg)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return serialize_home_and_away(res)


@app.post("/api/batch/preset")
def batch_preset(req: BatchPresetRequest) -> dict[str, Any]:
    store, policies = _get_mode_resources(req.mode)
    cfg = _make_config(req.cutoffs)
    if req.source == "curated":
        p = US_SIM_CLAIMS_CSV if req.mode == "us" else INDIA_SIM_CLAIMS_CSV
        df = pd.read_csv(p, keep_default_na=False)
    else:
        n = 1000 if req.source == "1000" else 10000
        df = build_us_simulated_claims(n, seed=2027) if req.mode == "us" else build_india_simulated_claims(n, seed=2027)
    res = evaluate_batch(df, policies=policies, store=store, config=cfg)
    return _serialize_batch(res)


@app.post("/api/batch/upload")
async def batch_upload(
    file: Annotated[UploadFile, File()],
    mode: Annotated[ModeType, Query()] = "us",
    warn_percentile: Annotated[float, Query(gt=0, lt=100)] = 75.0,
    flag_percentile: Annotated[float, Query(gt=0, lt=100)] = 90.0,
    min_prices: Annotated[int, Query(ge=3, le=50)] = 8,
) -> dict[str, Any]:
    store, policies = _get_mode_resources(mode)
    cfg = _make_config(CutoffsModel(warn_percentile=warn_percentile, flag_percentile=flag_percentile, min_prices=min_prices))
    raw_bytes = await file.read()
    try:
        df = pd.read_csv(io.BytesIO(raw_bytes), keep_default_na=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse CSV: {exc}") from exc
    if df.empty:
        raise HTTPException(status_code=400, detail="Uploaded CSV has no rows.")
    res = evaluate_batch(df, policies=policies, store=store, config=cfg)
    return _serialize_batch(res)


@app.get("/api/sample-claims-csv")
def download_sample_claims(mode: Annotated[ModeType, Query()] = "us") -> Response:
    path = US_SIM_CLAIMS_CSV if mode == "us" else INDIA_SIM_CLAIMS_CSV
    return Response(
        content=path.read_text(encoding="utf-8"),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="simulated_{mode}_claims.csv"'},
    )


@app.get("/api/price-template")
def download_price_template(mode: Annotated[ModeType, Query()] = "us") -> Response:
    store, _ = _get_mode_resources(mode)
    h_df = store.load_hospitals_df()
    if mode == "us":
        rows = [
            {
                "hospital": r["hospital"],
                "procedure_code": "73721",
                "setting": "outpatient",
                "charge_type": "facility",
                "payer": "Aetna",
                "plan": "Commercial",
                "amount": "",
                "currency": "USD",
                "source": "Hospital MRF JSON/CSV URL",
                "date_collected": "",
                "status": "official",
            }
            for r in h_df.to_dict(orient="records")
        ]
    else:
        rows = [
            {
                "hospital": r["hospital"],
                "procedure_code": "RI106",
                "accreditation": r.get("accreditation", "NABH"),
                "scheme": "All",
                "amount": "",
                "currency": "INR",
                "source": "Hospital counter/email quote or tariff PDF",
                "date_collected": "",
                "status": "written_quote",
                "rate_kind": "hospital_price",
            }
            for r in h_df.to_dict(orient="records")
        ]
    buf = io.StringIO()
    pd.DataFrame(rows).to_csv(buf, index=False)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{mode}_price_template.csv"'},
    )


@app.post("/api/prices/upload")
async def upload_prices(
    file: Annotated[UploadFile, File()],
    mode: Annotated[ModeType, Query()] = "us",
) -> dict[str, Any]:
    store, _ = _get_mode_resources(mode)
    raw_bytes = await file.read()
    try:
        df = pd.read_csv(io.BytesIO(raw_bytes), dtype=str, keep_default_na=False)
        report = store.ingest_uploaded_prices(df)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"mode": mode, "report": report, "store_summary": store.get_summary()}


@app.delete("/api/prices")
def reset_prices(mode: Annotated[ModeType, Query()] = "us") -> dict[str, Any]:
    store, _ = _get_mode_resources(mode)
    store.reset_uploaded_prices()
    return {"mode": mode, "store_summary": store.get_summary()}


@app.get("/api/data")
def get_data_and_rules(mode: Annotated[ModeType, Query()] = "us") -> dict[str, Any]:
    store, policies = _get_mode_resources(mode)
    df = store.get_all_prices_df()
    clean_prices = df.where(pd.notna(df), None).to_dict(orient="records")
    return {
        "mode": mode,
        "currency": store.currency,
        "disclaimer": REVIEW_AID_DISCLAIMER,
        "prices": clean_prices,
        "hospitals": store.load_hospitals_df().to_dict(orient="records"),
        "policies": policies,
        "criteria_matrix": CRITERIA_MATRIX[mode],
        "audit": store.load_audit(),
        "store_summary": store.get_summary(),
        "required_price_columns": US_SCHEMA_COLS if mode == "us" else INDIA_SCHEMA_COLS,
    }
