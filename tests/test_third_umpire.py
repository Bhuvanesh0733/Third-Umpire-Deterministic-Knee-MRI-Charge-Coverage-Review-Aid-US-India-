"""Pytest suite for Third Umpire — Isolated US (Real MRFs) & India (Coimbatore) Modes."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

from scripts.generate_claims import (
    build_india_simulated_claims,
    build_us_simulated_claims,
)
from scripts.prepare_data import (
    INDIA_PATHS,
    INDIA_SCHEMA_COLS,
    US_SCHEMA_COLS,
    clean_prices_df,
)
from src.data_store import (
    POS_ABOVE_P_FLAG,
    POS_ABOVE_REF,
    POS_AT_OR_BELOW_REF,
    POS_BELOW_P_WARN,
    POS_BETWEEN_P,
    POS_MISSING_PRICE,
    POS_NO_DATA,
    POS_TOO_FEW,
    MarketStore,
    compare_price_to_benchmark,
    format_money,
)
from src.home_and_away import build_home_and_away, haversine_km_and_miles
from src.rules_engine import (
    COVERAGE_MET,
    COVERAGE_MISSING,
    COVERAGE_NOT_MET,
    RULE_MET,
    RULE_MISSING,
    RULE_NOT_MET,
    RULE_WAIVED,
    compute_cost_share,
    evaluate_policy,
    evaluate_waiting_period_rule,
    load_policies,
    normalize_claim,
)
from src.verdict import (
    REVIEW_AID_DISCLAIMER,
    VERDICT_FAIR,
    VERDICT_FLAGGED,
    VERDICT_NO_DATA,
    VERDICT_UMPIRES_CALL,
    compare_schemes,
    compute_verdict,
    evaluate_batch,
    evaluate_claim,
    top_labels,
)


@pytest.fixture(scope="module")
def us_policies() -> dict:
    return load_policies("us")


@pytest.fixture(scope="module")
def india_policies() -> dict:
    return load_policies("india")


@pytest.fixture(scope="module")
def india_store() -> MarketStore:
    s = MarketStore("india")
    yield s
    s.close()


@pytest.fixture(scope="module")
def us_store() -> MarketStore:
    s = MarketStore("us")
    yield s
    s.close()


def _india_claim(**overrides) -> dict:
    base = {
        "data_origin": "simulated_claim",
        "procedure_code": "RI106",
        "scheme": "CGHS",
        "hospital": "PSG Hospitals",
        "accreditation": "NABH",
        "price": 2950,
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
    }
    base.update(overrides)
    return base


def _us_claim(**overrides) -> dict:
    base = {
        "data_origin": "simulated_claim",
        "procedure_code": "73721",
        "scheme": "Insurer A",
        "hospital": "Advocate Christ Medical Center",
        "setting": "outpatient",
        "charge_type": "facility",
        "price": 1200,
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
        "formal_pt_completed": False,
        "clinical_reevaluation_done": False,
        "arthroscopy_already_planned": False,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Real US MRF dataset integrity (>= 8 comparable rows per payer & plan)
# ---------------------------------------------------------------------------
def test_real_us_mrf_store_loaded_with_comparable_slices(us_store: MarketStore) -> None:
    summary = us_store.get_summary()
    assert summary["currency"] == "USD"
    assert summary["eligible_price_rows"] == 53
    assert summary["unverified_rows"] == 0
    assert summary["missing_files"] == []

    df = us_store.get_all_prices_df()
    assert (df["currency"] == "USD").all()
    assert (df["status"] == "official").all()
    assert (df["procedure_code"] == "73721").all()
    assert (df["setting"].str.lower() == "outpatient").all()
    assert (df["charge_type"].str.lower() == "facility").all()
    assert (df["amount"] > 0).all()
    assert "Advocate Christ Medical Center" in set(df["hospital"])

    counts = df.groupby(["payer", "plan", "setting", "charge_type"]).size()
    assert len(counts) == 5
    for key, cnt in counts.items():
        assert cnt >= 8, f"Expected >= 8 rows for {key}, got {cnt}"


def test_empty_us_store_reports_simplified_missing_banner(tmp_path: Path) -> None:
    missing_raw = tmp_path / "does_not_exist.csv"
    missing_pq = tmp_path / "does_not_exist.parquet"
    s = MarketStore("us", prices_path=missing_pq)
    s.raw_prices_path = missing_raw
    try:
        missing = s.get_missing_files()
        assert missing
        assert missing[0]["reason"] == "No US prices loaded. Upload a price file."
        assert missing[0]["required_columns"] == US_SCHEMA_COLS
    finally:
        s.close()


# ---------------------------------------------------------------------------
# 2. Price source schema, status validation & unverified exclusion
# ---------------------------------------------------------------------------
def test_price_schema_excludes_unverified_and_wrong_currency(tmp_path: Path) -> None:
    raw = pd.DataFrame([
        {
            "hospital": "PSG Hospitals", "procedure_code": "RI106", "accreditation": "NABH",
            "scheme": "All", "amount": "5200", "currency": "INR",
            "source": "Hospital quote sheet", "date_collected": "2026-12-20", "status": "written_quote",
        },
        {
            "hospital": "KG Hospital", "procedure_code": "RI106", "accreditation": "NABH",
            "scheme": "All", "amount": "9900", "currency": "INR",
            "source": "Word of mouth", "date_collected": "2026-12-20", "status": "unverified",
        },
        {
            "hospital": "Ganga Hospital", "procedure_code": "RI106", "accreditation": "NABH",
            "scheme": "All", "amount": "6100", "currency": "INR",
            "source": "", "date_collected": "2026-12-20", "status": "official",
        },
        {
            "hospital": "KMCH (Kovai Medical Center and Hospital)", "procedure_code": "RI106", "accreditation": "NABH",
            "scheme": "All", "amount": "1200", "currency": "USD",
            "source": "Bad row", "date_collected": "2026-12-20", "status": "official",
        },
    ])
    known = set(MarketStore("india").load_hospitals_df()["hospital"])
    clean_df, report = clean_prices_df(
        raw,
        expected_currency="INR",
        valid_codes={"RI106", "RI108"},
        schema_cols=INDIA_SCHEMA_COLS,
        known_hospitals=known,
    )
    assert report["dropped_wrong_currency"] == 1
    assert report["eligible_for_verdicts"] == 1
    assert report["unverified_excluded_from_verdicts"] == 2
    assert len(clean_df) == 3

    tmp_pq = tmp_path / "india_test.parquet"
    refs = pd.DataFrame([{
        "hospital": "CGHS Ref", "procedure_code": "RI106", "accreditation": "NABH",
        "scheme": "CGHS", "amount": 3000.0, "currency": "INR",
        "source": "MoHFW CGHS O.M.", "date_collected": "2026-12-24", "status": "official", "rate_kind": "cghs_reference",
    }])
    pd.concat([refs, clean_df], ignore_index=True).to_parquet(tmp_pq, index=False)

    s = MarketStore("india", prices_path=tmp_pq)
    try:
        elig_df, unv_cnt = s.get_comparable_rows(procedure_code="RI106", accreditation="NABH")
        assert len(elig_df) == 1
        assert elig_df.iloc[0]["hospital"] == "PSG Hospitals"
        assert unv_cnt == 2
    finally:
        s.close()


# ---------------------------------------------------------------------------
# 3. India mode < 8 prices: no percentile, CGHS ref + %, never Flagged alone
# ---------------------------------------------------------------------------
def test_india_under_8_prices_uses_cghs_ref_and_never_flags_alone(
    india_policies: dict, india_store: MarketStore
) -> None:
    d_nabh = evaluate_claim(_india_claim(price=5400, accreditation="NABH"), policies=india_policies, store=india_store)
    assert d_nabh.price.benchmark.method == "india_cghs_reference"
    assert d_nabh.price.percentile_rank is None
    assert d_nabh.price.delta_amount == 2400.0
    assert d_nabh.price.delta_percent == 80.0
    assert d_nabh.price.position == POS_ABOVE_REF
    assert d_nabh.coverage_label == "met"
    assert d_nabh.price_label == "high"
    assert d_nabh.verdict == VERDICT_UMPIRES_CALL
    assert "not a cap on private hospitals" in d_nabh.price.explanation.lower()

    d_non = evaluate_claim(_india_claim(price=2550, accreditation="Non-NABH"), policies=india_policies, store=india_store)
    assert d_non.price.benchmark.reference_rate == 2550.0
    assert d_non.price.delta_amount == 0.0
    assert d_non.price.position == POS_AT_OR_BELOW_REF
    assert d_non.coverage_label == "met"
    assert d_non.price_label == "fair"
    assert d_non.verdict == VERDICT_FAIR

    d_below = evaluate_claim(_india_claim(price=2040, accreditation="Non-NABH"), policies=india_policies, store=india_store)
    assert d_below.price.delta_amount == -510.0
    assert d_below.price.delta_percent == -20.0
    assert d_below.verdict == VERDICT_FAIR


# ---------------------------------------------------------------------------
# 4. Separate "no data" from "Umpire's Call", top labels & insurer share math
# ---------------------------------------------------------------------------
def test_no_data_separated_from_umpires_call_and_top_labels(
    us_policies: dict, us_store: MarketStore
) -> None:
    d_nd = evaluate_claim(
        _us_claim(setting="inpatient", formal_pt_completed=True, clinical_reevaluation_done=True),
        policies=us_policies,
        store=us_store,
    )
    assert d_nd.price.position == POS_NO_DATA
    assert d_nd.verdict == VERDICT_NO_DATA
    assert d_nd.coverage_label == "met"
    assert d_nd.price_label == "not assessed"

    assert top_labels(COVERAGE_MET, POS_BELOW_P_WARN) == ("met", "fair")
    assert top_labels(COVERAGE_NOT_MET, POS_ABOVE_P_FLAG) == ("not met", "high")
    assert top_labels(COVERAGE_MISSING, POS_NO_DATA) == ("missing information", "not assessed")


def test_estimated_insurer_share_formula_and_assumption_note() -> None:
    cs = compute_cost_share(
        normalize_claim(_us_claim(price=1200, deductible_remaining=250, copay_percent=20), mode="us"),
        currency="USD",
    )
    assert cs.available is True
    assert cs.deductible_applied == 250.0
    assert cs.after_deductible == 950.0
    assert cs.copay_amount == 190.0
    assert cs.estimated_patient_share == 440.0
    assert cs.estimated_insurer_share == 760.0
    assert cs.formula_text == "($1,200 − $250) × 80% = $760"
    assert cs.allowed_assumption_note == "Assumes $1,200 is the allowed amount."

    cs_waived = compute_cost_share(
        normalize_claim(_us_claim(price=1200, deductible_remaining=250, copay_percent=20, rider_copay_waiver=True), mode="us"),
        currency="USD",
    )
    assert cs_waived.copay_amount == 0.0
    assert cs_waived.estimated_patient_share == 250.0
    assert cs_waived.estimated_insurer_share == 950.0
    assert cs_waived.formula_text == "($1,200 − $250) × 100% = $950"

    cs_miss = compute_cost_share(
        normalize_claim(_us_claim(deductible_remaining=None, copay_percent=None), mode="us"),
        currency="USD",
    )
    assert cs_miss.available is False
    assert "Deductible remaining" in cs_miss.missing_fields
    assert "Co-pay percentage" in cs_miss.missing_fields


# ---------------------------------------------------------------------------
# 5. Policy rules: plain-English failures, source_type, no deductible in rules
# ---------------------------------------------------------------------------
def test_deductible_excluded_from_coverage_rules_and_plain_english_failures(
    us_policies: dict, india_policies: dict
) -> None:
    ev_us = evaluate_policy(
        us_policies["Insurer B"],
        _us_claim(
            checklist_clinical_indication=False,
            checklist_prior_xray=False,
            weeks_conservative_therapy=1,
            clinical_reevaluation_done=False,
        ),
        mode="us",
    )
    fields = {r.field for r in ev_us.rule_results}
    assert "deductible_remaining" not in fields
    assert "copay_percent" not in fields
    assert all(r.rule_id != "POL-COST" for r in ev_us.rule_results)

    assert ev_us.status == COVERAGE_NOT_MET
    for r in ev_us.failed_rules:
        assert "does not meet requirement" not in r.detail.lower()
        assert len(r.detail) > 20
        assert r.source
        assert r.source_type in ("sourced", "illustrative")

    pol_wait = next(r for r in ev_us.rule_results if r.rule_id == "POL-WAIT")
    assert pol_wait.source_type == "illustrative"

    ev_in = evaluate_policy(india_policies["CGHS"], _india_claim(), mode="india")
    cghs04 = next(r for r in ev_in.rule_results if r.rule_id == "CGHS-04")
    assert cghs04.source_type == "illustrative"
    assert all(r.source and r.source_type in ("sourced", "illustrative") for r in ev_in.rule_results)


def test_waiting_period_deterministic_cases() -> None:
    r_met = evaluate_waiting_period_rule(normalize_claim(_india_claim(policy_start_date="2026-10-01", scan_date="2026-11-15", waiting_period_days=30)), "CGHS")
    assert r_met.status == RULE_MET

    r_fail = evaluate_waiting_period_rule(normalize_claim(_india_claim(policy_start_date="2026-11-01", scan_date="2026-11-16", waiting_period_days=30)), "CGHS")
    assert r_fail.status == RULE_NOT_MET
    assert "short of the 30-day waiting period" in r_fail.detail

    r_rider = evaluate_waiting_period_rule(normalize_claim(_india_claim(policy_start_date="2026-11-10", scan_date="2026-11-15", waiting_period_days=90, rider_no_waiting_period=True)), "CGHS")
    assert r_rider.status == RULE_WAIVED

    r_miss = evaluate_waiting_period_rule(normalize_claim(_india_claim(policy_start_date=None)), "CGHS")
    assert r_miss.status == RULE_MISSING
    assert "Policy start date" in r_miss.missing_fields

    r_pre = evaluate_waiting_period_rule(normalize_claim(_india_claim(policy_start_date="2026-11-20", scan_date="2026-11-15", rider_no_waiting_period=True)), "CGHS")
    assert r_pre.status == RULE_NOT_MET


def test_missing_policy_inputs_return_umpires_call_and_name_fields(
    india_policies: dict, india_store: MarketStore
) -> None:
    d = evaluate_claim(
        _india_claim(policy_start_date=None, deductible_remaining=None, copay_percent=None),
        policies=india_policies,
        store=india_store,
    )
    assert d.verdict == VERDICT_UMPIRES_CALL
    assert d.coverage_label == "missing information"
    assert "Policy start date" in d.missing_items
    assert "Deductible remaining" in d.missing_items
    assert "Co-pay percentage" in d.missing_items


def test_employer_rider_waives_conservative_therapy_in_us(us_policies: dict) -> None:
    ev_fail = evaluate_policy(
        us_policies["Insurer B"],
        _us_claim(weeks_conservative_therapy=0, clinical_reevaluation_done=False, rider_prior_auth_waiver=False),
        mode="us",
    )
    assert ev_fail.status == COVERAGE_NOT_MET

    ev_waived = evaluate_policy(
        us_policies["Insurer B"],
        _us_claim(weeks_conservative_therapy=0, clinical_reevaluation_done=False, rider_prior_auth_waiver=True),
        mode="us",
    )
    assert ev_waived.status == COVERAGE_MET
    assert any(r.status == RULE_WAIVED for r in ev_waived.rule_results)


def test_checklist_unconfirmed_returns_missing_umpires_call(india_policies: dict, india_store: MarketStore) -> None:
    d = evaluate_claim(
        _india_claim(checklist_clinical_indication=None),
        policies=india_policies,
        store=india_store,
    )
    assert d.coverage.status == COVERAGE_MISSING
    assert d.verdict == VERDICT_UMPIRES_CALL
    assert d.coverage.checklist_answered == 3


@pytest.mark.parametrize(
    "cov,pos,expected",
    [
        (COVERAGE_MET, POS_BELOW_P_WARN, VERDICT_FAIR),
        (COVERAGE_MET, POS_BETWEEN_P, VERDICT_UMPIRES_CALL),
        (COVERAGE_MET, POS_ABOVE_P_FLAG, VERDICT_FLAGGED),
        (COVERAGE_MET, POS_AT_OR_BELOW_REF, VERDICT_FAIR),
        (COVERAGE_MET, POS_ABOVE_REF, VERDICT_UMPIRES_CALL),
        (COVERAGE_MET, POS_TOO_FEW, VERDICT_UMPIRES_CALL),
        (COVERAGE_MET, POS_MISSING_PRICE, VERDICT_UMPIRES_CALL),
        (COVERAGE_MET, POS_NO_DATA, VERDICT_NO_DATA),
        (COVERAGE_NOT_MET, POS_AT_OR_BELOW_REF, VERDICT_FLAGGED),
        (COVERAGE_MISSING, POS_AT_OR_BELOW_REF, VERDICT_UMPIRES_CALL),
        (COVERAGE_MISSING, POS_ABOVE_P_FLAG, VERDICT_FLAGGED),
        (COVERAGE_NOT_MET, POS_NO_DATA, VERDICT_NO_DATA),
    ],
)
def test_verdict_matrix_all_cells(cov: str, pos: str, expected: str) -> None:
    verdict, _ = compute_verdict(cov, pos)
    assert verdict == expected


def test_us_peer_percentiles_on_real_mrf_data(us_policies: dict, us_store: MarketStore) -> None:
    # Real US 3-way split at $1,200 on Advocate Christ Medical Center (outpatient facility)
    d_a = evaluate_claim(_us_claim(scheme="Insurer A", price=1200, formal_pt_completed=True, clinical_reevaluation_done=True), policies=us_policies, store=us_store)
    assert d_a.price.benchmark.sufficient_data is True
    assert d_a.price.benchmark.peer_count == 11
    assert d_a.price_label == "fair"
    assert d_a.verdict == VERDICT_FAIR

    d_b = evaluate_claim(_us_claim(scheme="Insurer B", price=1200, weeks_conservative_therapy=6, formal_pt_completed=True, clinical_reevaluation_done=True), policies=us_policies, store=us_store)
    assert d_b.price.benchmark.peer_count == 10
    assert d_b.price.position == POS_ABOVE_P_FLAG
    assert d_b.price_label == "high"
    assert d_b.verdict == VERDICT_FLAGGED

    d_c = evaluate_claim(_us_claim(scheme="Insurer C", price=1200, weeks_conservative_therapy=4, formal_pt_completed=True, clinical_reevaluation_done=True), policies=us_policies, store=us_store)
    assert d_c.price.benchmark.peer_count == 14
    assert d_c.price_label == "fair"
    assert d_c.verdict == VERDICT_FAIR

    bm, rows = us_store.get_benchmark(procedure_code="73721", setting="outpatient", charge_type="facility", payer="Blue Cross Blue Shield", plan="PPO")
    pc = compare_price_to_benchmark(3000.0, bm, peer_rows=rows)
    assert pc.position == POS_ABOVE_P_FLAG


def test_money_formatting_and_disclaimer(india_policies: dict, india_store: MarketStore) -> None:
    assert format_money(125000, "INR") == "₹1,25,000"
    assert format_money(1250, "USD") == "$1,250"
    d = evaluate_claim(_india_claim(), policies=india_policies, store=india_store)
    assert "cannot approve" in d.disclaimer.lower()
    assert REVIEW_AID_DISCLAIMER == d.disclaimer


# ---------------------------------------------------------------------------
# 6. Home & Away (US real Chicago MRFs + hidden empty map + India Coimbatore)
# ---------------------------------------------------------------------------
def test_home_and_away_us_real_hospitals_and_empty_slice(
    us_policies: dict, us_store: MarketStore
) -> None:
    ha_a = build_home_and_away(_us_claim(scheme="Insurer A", hospital="Advocate Christ Medical Center"), policies=us_policies, store=us_store)
    assert len(ha_a.points) == 11
    assert ha_a.skipped_count == 4
    assert ha_a.figure is not None
    assert ha_a.payer_label == "Aetna" and ha_a.plan_label == "Commercial"
    assert any(p.is_home and p.hospital == "Advocate Christ Medical Center" for p in ha_a.points)

    ha_c = build_home_and_away(_us_claim(scheme="Insurer C", hospital="Advocate Christ Medical Center"), policies=us_policies, store=us_store)
    assert len(ha_c.points) == 14
    assert ha_c.skipped_count == 1

    # No-data slice hides chart (figure=None) and lists why all 15 hospitals were skipped
    ha_empty = build_home_and_away(_us_claim(scheme="Insurer A", setting="inpatient"), policies=us_policies, store=us_store)
    assert ha_empty.points == []
    assert ha_empty.figure is None
    assert ha_empty.skipped_count == 15


def test_home_and_away_coimbatore_excludes_unverified(
    india_policies: dict, india_store: MarketStore
) -> None:
    ha = build_home_and_away(_india_claim(scheme="CGHS", hospital="PSG Hospitals"), policies=india_policies, store=india_store)
    assert len(ha.points) == 3
    assert ha.skipped_count == 6
    assert ha.figure is not None
    assert all(p.status in ("official", "written_quote", "public_listing") for p in ha.points)
    km, _ = haversine_km_and_miles(11.01884, 77.00731, 11.04169, 77.04078)
    assert 4.0 <= km <= 5.0


# ---------------------------------------------------------------------------
# 7. Batch loads benchmarks once per batch + timing fields + FastAPI API
# ---------------------------------------------------------------------------
def test_batch_loads_benchmarks_once_per_batch(
    us_policies: dict, us_store: MarketStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"load": 0, "single": 0}
    orig_load = us_store.load_all_benchmarks
    orig_single = us_store.get_benchmark

    def spy_load(*args, **kwargs):
        calls["load"] += 1
        return orig_load(*args, **kwargs)

    def spy_single(*args, **kwargs):
        calls["single"] += 1
        return orig_single(*args, **kwargs)

    monkeypatch.setattr(us_store, "load_all_benchmarks", spy_load)
    monkeypatch.setattr(us_store, "get_benchmark", spy_single)

    us_df = build_us_simulated_claims(500)
    assert (us_df["data_origin"] == "simulated_claim").all()
    r_us = evaluate_batch(us_df, policies=us_policies, store=us_store)
    assert r_us.total_claims == 500
    assert calls["load"] == 1
    assert calls["single"] == 0
    assert r_us.store_load_seconds >= 0.0
    assert r_us.rules_load_seconds >= 0.0
    assert r_us.evaluation_seconds >= 0.0


def test_simulated_india_batch(india_policies: dict, india_store: MarketStore) -> None:
    in_df = build_india_simulated_claims(500)
    assert (in_df["data_origin"] == "simulated_claim").all()
    r_in = evaluate_batch(in_df, policies=india_policies, store=india_store)
    assert r_in.total_claims == 500 and r_in.currency == "INR"


def test_api_both_modes_and_concurrency() -> None:
    from fastapi.testclient import TestClient

    from server import app

    client = TestClient(app)
    assert client.get("/").status_code == 200
    for asset in ("/static/styles.css", "/static/charts.js", "/static/app.js", "/vendor/plotly.min.js"):
        assert client.get(asset).status_code == 200

    meta_us = client.get("/api/meta?mode=us").json()
    assert meta_us["currency"] == "USD"
    assert meta_us["store_summary"]["eligible_price_rows"] == 53
    assert meta_us["store_summary"]["missing_files"] == []
    assert "Commercial" in meta_us["plans"]

    meta_in = client.get("/api/meta?mode=india").json()
    assert meta_in["currency"] == "INR"
    assert meta_in["store_summary"]["unverified_rows"] == 2

    # Switch US: no deductible/co-pay in coverage comparison, insurer share formula present
    c_us = meta_us["presets"][0]["claim"]
    sw_us = client.post("/api/switch", json={"mode": "us", "claim": c_us}).json()
    assert all("deductible" not in row["criterion"].lower() for row in sw_us["diff_rows"])
    da = sw_us["decisions"]["Insurer A"]
    assert da["coverage_label"] == "met"
    assert da["price_label"] == "fair"
    assert da["coverage"]["cost_share"]["estimated_insurer_share"] == 760.0
    assert da["coverage"]["cost_share"]["formula_text"] == "($1,200 − $250) × 80% = $760"
    assert da["coverage"]["cost_share"]["allowed_assumption_note"] == "Assumes $1,200 is the allowed amount."

    # No-data preset separates headline & hides map figure
    nd_claim = next(p["claim"] for p in meta_us["presets"] if p["id"] == "us_no_data_inpatient")
    nd_res = client.post("/api/review", json={"mode": "us", "claim": nd_claim}).json()
    assert nd_res["verdict"] == VERDICT_NO_DATA
    assert nd_res["coverage_label"] == "met"
    assert nd_res["price_label"] == "not assessed"
    ha_nd = client.post("/api/home-and-away", json={"mode": "us", "claim": nd_claim}).json()
    assert ha_nd["points"] == [] and ha_nd["figure"] is None

    # Switch scheme in India mode (Above CGHS -> Umpire's Call, never Flagged alone)
    c_in = meta_in["presets"][0]["claim"]
    sw_in = client.post("/api/switch", json={"mode": "india", "claim": c_in}).json()
    assert sw_in["decisions"]["CGHS"]["verdict"] == VERDICT_UMPIRES_CALL
    assert sw_in["decisions"]["CGHS"]["price"]["percentile_rank"] is None
    assert sw_in["decisions"]["CMCHIS (Tamil Nadu)"]["verdict"] == VERDICT_FLAGGED
    assert all("deductible" not in row["criterion"].lower() for row in sw_in["diff_rows"])

    # India paths isolated from US paths
    assert INDIA_PATHS["processed_prices"].name == "india_prices.parquet"

    # Concurrent multi-mode thread safety
    def _hit(i: int) -> int:
        if i % 4 == 0:
            return client.get("/api/meta?mode=us").status_code
        if i % 4 == 1:
            return client.get("/api/data?mode=india").status_code
        if i % 4 == 2:
            return client.post("/api/home-and-away", json={"mode": "india", "claim": c_in}).status_code
        return client.post("/api/switch", json={"mode": "us", "claim": c_us}).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(code == 200 for code in pool.map(_hit, range(24)))


def test_switch_result_helper_consistent(india_policies: dict, india_store: MarketStore) -> None:
    sw = compare_schemes(_india_claim(price=2950, rider_opd_cover=None), policies=india_policies, store=india_store)
    assert sw.verdict_differs is True
    assert sw.decisions["CGHS"].verdict == VERDICT_FAIR
    assert sw.decisions["CMCHIS (Tamil Nadu)"].verdict == VERDICT_FLAGGED
    assert sw.decisions["Retail Health (IRDAI)"].verdict == VERDICT_UMPIRES_CALL
