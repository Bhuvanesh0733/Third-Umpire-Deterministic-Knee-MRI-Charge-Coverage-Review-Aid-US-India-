"""Single authoritative verdict matrix, Switch comparison, and profiled batch runner.

Key guarantees:
- Two explicit top-level labels on every decision:
    * ``coverage_label``: "met" | "not met" | "missing information"
    * ``price_label``: "fair" | "high" | "not assessed"
- Separates ``Price not assessed: no data`` from ``Umpire's Call``.
- ``evaluate_batch`` loads prices ONCE (single DuckDB scan) and policies ONCE per batch.
- Review aid only — zero live LLM calls, cannot approve claims.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from src.data_store import (
    POS_ABOVE_P_FLAG,
    POS_ABOVE_REF,
    POS_AT_OR_BELOW_REF,
    POS_BELOW_P_WARN,
    POS_BETWEEN_P,
    POS_MISSING_BENCH,
    POS_MISSING_PRICE,
    POS_NO_DATA,
    POS_TOO_FEW,
    MarketStore,
    PriceBenchmark,
    PriceComparison,
    compare_price_to_benchmark,
)
from src.rules_engine import (
    COVERAGE_MET,
    COVERAGE_MISSING,
    COVERAGE_NOT_MET,
    CoverageEvaluation,
    evaluate_policy,
    normalize_claim,
)

VERDICT_FAIR = "Fair"
VERDICT_UMPIRES_CALL = "Umpire's Call"
VERDICT_FLAGGED = "Flagged"
VERDICT_NO_DATA = "Price not assessed: no data"

REVIEW_AID_DISCLAIMER = "Review aid only — cannot approve, deny, or guarantee claims."


@dataclass(frozen=True)
class VerdictConfig:
    warn_percentile: float = 75.0
    flag_percentile: float = 90.0
    min_prices: int = 8

    def __post_init__(self) -> None:
        if not (0 < self.warn_percentile < self.flag_percentile < 100):
            raise ValueError("Percentiles must satisfy 0 < warn_percentile < flag_percentile < 100")
        if self.min_prices < 3:
            raise ValueError("min_prices must be at least 3")


@dataclass(frozen=True)
class ClaimDecision:
    mode: str
    currency: str
    scheme: str
    verdict: str  # Fair | Umpire's Call | Flagged | Price not assessed: no data
    coverage_label: str  # met | not met | missing information
    price_label: str  # fair | high | not assessed
    coverage: CoverageEvaluation
    price: PriceComparison
    verdict_reason: str
    missing_items: list[str]
    disclaimer: str
    reasons: list[str]


@dataclass(frozen=True)
class SwitchResult:
    mode: str
    decisions: dict[str, ClaimDecision]
    verdict_differs: bool
    coverage_differs: bool
    unique_verdicts: list[str]


@dataclass(frozen=True)
class BatchResult:
    mode: str
    currency: str
    results_df: pd.DataFrame
    total_claims: int
    total_seconds: float
    store_load_seconds: float
    rules_load_seconds: float
    evaluation_seconds: float
    claims_per_second: float
    ms_per_claim: float
    verdict_counts: dict[str, int]
    scheme_verdict_counts: pd.DataFrame
    errors: list[str]


def top_labels(coverage_status: str, price_position: str) -> tuple[str, str]:
    """Return crisp (coverage_label, price_label) strings shown at the top of Review."""
    cov_lbl = {
        COVERAGE_MET: "met",
        COVERAGE_NOT_MET: "not met",
        COVERAGE_MISSING: "missing information",
    }.get(coverage_status, "missing information")

    if price_position in (POS_BELOW_P_WARN, POS_AT_OR_BELOW_REF):
        price_lbl = "fair"
    elif price_position in (POS_BETWEEN_P, POS_ABOVE_P_FLAG, POS_ABOVE_REF):
        price_lbl = "high"
    else:
        price_lbl = "not assessed"
    return cov_lbl, price_lbl


def compute_verdict(coverage_status: str, price_position: str) -> tuple[str, str]:
    """Single source-of-truth verdict matrix shared across Review, Switch, Map & Batch.

    - With NO prices (POS_NO_DATA) -> "Price not assessed: no data" (distinct from Umpire's Call!).
    - Above flag percentile (n >= min_prices) -> Flagged (any coverage).
    - Criteria not met -> Flagged.
    - India < 8 above CGHS ref -> Umpire's Call (never Flagged on price alone).
    - Borderline watch band, missing info, missing price, or too few (0 < n < min_prices) -> Umpire's Call.
    - Criteria met + Fair price -> Fair.
    """
    if price_position == POS_NO_DATA:
        return VERDICT_NO_DATA, "No comparable price data is loaded for this procedure and plan."

    if price_position == POS_ABOVE_P_FLAG:
        return VERDICT_FLAGGED, "Charge exceeds the peer flag percentile threshold (n ≥ min prices)."

    if coverage_status == COVERAGE_NOT_MET:
        return VERDICT_FLAGGED, "One or more required policy, waiting-period, or checklist criteria were not met."

    if coverage_status == COVERAGE_MISSING:
        return VERDICT_UMPIRES_CALL, "Required policy, benefits, or checklist information is missing."

    if price_position == POS_ABOVE_REF:
        return (
            VERDICT_UMPIRES_CALL,
            "Charge exceeds the CGHS reference rate, which is a reference (not a private-hospital cap) — manual review required.",
        )

    if price_position in (POS_TOO_FEW, POS_MISSING_PRICE, POS_MISSING_BENCH):
        return VERDICT_UMPIRES_CALL, f"Policy checks met, but price requires manual review ({price_position.lower()})."

    if price_position == POS_BETWEEN_P:
        return VERDICT_UMPIRES_CALL, "Policy checks met, and charge sits in the peer watch percentile band."

    if price_position in (POS_BELOW_P_WARN, POS_AT_OR_BELOW_REF):
        return VERDICT_FAIR, "Policy checks met and charge is within the benchmark."

    return VERDICT_UMPIRES_CALL, f"Manual review required ({coverage_status} / {price_position})."


def _resolve_payer_plan(policy: dict[str, Any], claim: dict[str, Any], mode: str) -> tuple[str | None, str | None]:
    if mode != "us":
        return None, None
    # Explicit claim payer/plan override if supplied, else use policy mapping (e.g. Aetna / Commercial)
    payer = claim.get("payer") or policy.get("price_payer") or policy.get("scheme")
    plan = claim.get("plan") or policy.get("price_plan")
    return payer, plan


def _build_reasons(coverage: CoverageEvaluation, price: PriceComparison) -> list[str]:
    out = [f"[{r.rule_id} NOT MET] {r.detail} — {r.source}" for r in coverage.failed_rules]
    out += [f"[{r.rule_id} MISSING] {r.detail} — {r.source}" for r in coverage.missing_rules]
    out += [f"[{r.rule_id} WAIVED] {r.detail} — {r.source}" for r in coverage.waived_rules]
    if not out:
        out.append(f"All {len(coverage.rule_results)} coverage checks met for {coverage.scheme}.")
    out.append(f"[PRICE] {price.explanation}")
    return out


def _collect_missing(coverage: CoverageEvaluation, price: PriceComparison) -> list[str]:
    items = list(coverage.missing_fields)
    if price.position == POS_MISSING_PRICE and "Billed amount" not in items:
        items.append("Billed amount")
    return items


def evaluate_claim(
    raw_claim: dict[str, Any],
    *,
    policies: dict[str, dict[str, Any]],
    store: MarketStore,
    config: VerdictConfig | None = None,
    scheme_override: str | None = None,
) -> ClaimDecision:
    cfg = config or VerdictConfig()
    claim = normalize_claim(raw_claim, mode=store.mode)
    scheme = scheme_override or claim.get("scheme") or next(iter(policies))
    if scheme not in policies:
        raise KeyError(f"Unknown scheme/insurer {scheme!r} for mode {store.mode!r}")

    pol = policies[scheme]
    # When switching umpire, always use each umpire's own payer/plan benchmark mapping
    payer, plan = (
        (pol.get("price_payer") or scheme, pol.get("price_plan"))
        if scheme_override and store.mode == "us"
        else _resolve_payer_plan(pol, claim, store.mode)
    )

    coverage = evaluate_policy(pol, claim, mode=store.mode, _normalized=True)
    bm, peer_rows = store.get_benchmark(
        procedure_code=claim.get("procedure_code") or ("73721" if store.mode == "us" else "RI106"),
        setting=claim.get("setting") or "outpatient",
        charge_type=claim.get("charge_type") or "facility",
        payer=payer,
        plan=plan,
        accreditation=claim.get("accreditation") or "NABH",
        warn_percentile=cfg.warn_percentile,
        flag_percentile=cfg.flag_percentile,
        min_prices=cfg.min_prices,
    )
    price = compare_price_to_benchmark(claim.get("price"), bm, peer_rows=peer_rows)
    verdict, v_reason = compute_verdict(coverage.status, price.position)
    cov_lbl, price_lbl = top_labels(coverage.status, price.position)

    return ClaimDecision(
        mode=store.mode,
        currency=store.currency,
        scheme=scheme,
        verdict=verdict,
        coverage_label=cov_lbl,
        price_label=price_lbl,
        coverage=coverage,
        price=price,
        verdict_reason=v_reason,
        missing_items=_collect_missing(coverage, price),
        disclaimer=REVIEW_AID_DISCLAIMER,
        reasons=_build_reasons(coverage, price),
    )


def compare_schemes(
    raw_claim: dict[str, Any],
    *,
    policies: dict[str, dict[str, Any]],
    store: MarketStore,
    config: VerdictConfig | None = None,
) -> SwitchResult:
    cfg = config or VerdictConfig()
    claim = normalize_claim(raw_claim, mode=store.mode)
    decisions = {
        scheme: evaluate_claim(claim, policies=policies, store=store, config=cfg, scheme_override=scheme)
        for scheme in policies
    }
    verdicts = [d.verdict for d in decisions.values()]
    coverages = [d.coverage.status for d in decisions.values()]
    return SwitchResult(
        mode=store.mode,
        decisions=decisions,
        verdict_differs=len(set(verdicts)) > 1,
        coverage_differs=len(set(coverages)) > 1,
        unique_verdicts=list(dict.fromkeys(verdicts)),
    )


def evaluate_batch(
    claims_df: pd.DataFrame,
    *,
    policies: dict[str, dict[str, Any]],
    store: MarketStore,
    config: VerdictConfig | None = None,
) -> BatchResult:
    """Load prices ONCE (single DuckDB scan) and rules ONCE, then evaluate all claims."""
    cfg = config or VerdictConfig()
    t0 = time.perf_counter()

    # 1. Load ALL price benchmarks in ONE DuckDB Parquet scan
    bench_table = store.load_all_benchmarks(
        warn_percentile=cfg.warn_percentile,
        flag_percentile=cfg.flag_percentile,
        min_prices=cfg.min_prices,
    )
    t_prices = time.perf_counter()

    # 2. Bind policy references & payer/plan mappings ONCE per batch
    policy_map: dict[str, dict[str, Any]] = dict(policies)
    payer_plan_map: dict[str, tuple[str | None, str | None]] = {
        k: ((v.get("price_payer") or k, v.get("price_plan")) if store.mode == "us" else (None, None))
        for k, v in policy_map.items()
    }
    empty_cache: dict[tuple, PriceBenchmark] = {}
    t_rules = time.perf_counter()

    default_code = "73721" if store.mode == "us" else "RI106"
    rows_out: list[dict[str, Any]] = []
    errors: list[str] = []

    for idx, raw in enumerate(claims_df.to_dict(orient="records")):
        claim = normalize_claim(raw, mode=store.mode)
        claim_id = claim.get("claim_id") or f"SIM-{idx + 1:05d}"
        scheme = claim.get("scheme")
        pol = policy_map.get(scheme)
        if pol is None:
            errors.append(f"Row {idx + 1} ({claim_id}): unknown scheme/insurer {scheme!r} for {store.mode} mode")
            continue

        code = claim.get("procedure_code") or default_code
        if store.mode == "us":
            mapped_payer, mapped_plan = payer_plan_map[scheme]
            payer = claim.get("payer") or mapped_payer
            plan = claim.get("plan") or mapped_plan
            setting = claim.get("setting") or "outpatient"
            ct = claim.get("charge_type") or "facility"
            key = (code, setting, ct, payer, plan)
        else:
            key = (code, claim.get("accreditation") or "NABH")

        bm = bench_table.get(key)
        if bm is None:
            bm = empty_cache.get(key)
            if bm is None:
                bm = PriceBenchmark(
                    mode=store.mode, currency=store.currency, method="no_data",
                    procedure_code=code, peer_count=0, unverified_excluded_count=0,
                    min_prices_required=cfg.min_prices, sufficient_data=False,
                    warn_percentile=cfg.warn_percentile, flag_percentile=cfg.flag_percentile,
                    peer_prices=np.array([], dtype=float), median_price=None, p_warn=None, p_flag=None,
                    reference_rate=None, reference_label=None, reference_source=None, reference_date=None,
                    non_cap_note=None, source_summary="No comparable prices loaded", date_range=None,
                )
                empty_cache[key] = bm

        coverage = evaluate_policy(pol, claim, mode=store.mode, _normalized=True)
        price_cmp = compare_price_to_benchmark(claim.get("price"), bm, peer_rows=None)
        verdict, v_reason = compute_verdict(coverage.status, price_cmp.position)
        cov_lbl, price_lbl = top_labels(coverage.status, price_cmp.position)
        missing = _collect_missing(coverage, price_cmp)

        rows_out.append({
            "claim_id": claim_id,
            "data_origin": claim.get("data_origin") or "simulated_claim",
            "scheme": scheme,
            "hospital": claim.get("hospital") or "Unspecified",
            "procedure_code": code,
            "price": claim.get("price"),
            "currency": store.currency,
            "coverage": coverage.status,
            "coverage_label": cov_lbl,
            "price_position": price_cmp.position,
            "price_label": price_lbl,
            "verdict": verdict,
            "insurer_share_est": coverage.cost_share.estimated_insurer_share,
            "missing_items": "; ".join(missing),
            "failed_rules": ", ".join(r.rule_id for r in coverage.failed_rules),
            "waived_rules": ", ".join(r.rule_id for r in coverage.waived_rules),
            "verdict_reason": v_reason,
        })

    t_end = time.perf_counter()
    df = pd.DataFrame(rows_out)
    total = len(rows_out)
    total_s = max(t_end - t0, 1e-9)

    verdict_order = [VERDICT_FAIR, VERDICT_UMPIRES_CALL, VERDICT_FLAGGED, VERDICT_NO_DATA]
    v_counts = {k: 0 for k in verdict_order}
    if not df.empty:
        vc = df["verdict"].value_counts().to_dict()
        for k in verdict_order:
            v_counts[k] = int(vc.get(k, 0))
        sc_vc = (
            df.groupby(["scheme", "verdict"])
            .size()
            .unstack(fill_value=0)
            .reindex(columns=verdict_order, fill_value=0)
            .reset_index()
        )
    else:
        sc_vc = pd.DataFrame(columns=["scheme", *verdict_order])

    return BatchResult(
        mode=store.mode,
        currency=store.currency,
        results_df=df,
        total_claims=total,
        total_seconds=total_s,
        store_load_seconds=max(t_prices - t0, 0.0),
        rules_load_seconds=max(t_rules - t_prices, 0.0),
        evaluation_seconds=max(t_end - t_rules, 0.0),
        claims_per_second=(total / total_s) if total else 0.0,
        ms_per_claim=(total_s * 1000.0 / total) if total else 0.0,
        verdict_counts=v_counts,
        scheme_verdict_counts=sc_vc,
        errors=errors,
    )
