"""Deterministic JSON policy & benefits evaluator (US & India isolated modes).

Handles:
- Policy start date, scan date, waiting period (exact day math; illustrative rule)
- Deductible remaining & co-pay percentage (deterministic patient/insurer share + formula)
- Employer / policy rider rules (OPD cover, prior-auth waiver, day-1 wait waiver, co-pay waiver)
- Short reviewer-confirmed medical checklist (NO free-text interpretation)
- Plain-English failure reasons and explicit ``source_type`` ("sourced" | "illustrative")
- Zero LLM calls at runtime. Review aid only — cannot approve claims.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

US_SCHEME_ORDER = ("Insurer A", "Insurer B", "Insurer C")
INDIA_SCHEME_ORDER = ("CGHS", "CMCHIS (Tamil Nadu)", "Retail Health (IRDAI)")

COVERAGE_MET = "Criteria met"
COVERAGE_NOT_MET = "Criteria not met"
COVERAGE_MISSING = "Information missing"

RULE_MET = "MET"
RULE_WAIVED = "WAIVED"
RULE_NOT_MET = "NOT_MET"
RULE_MISSING = "MISSING"

BOOLEAN_FIELDS = (
    "checklist_clinical_indication",
    "checklist_prescription_or_order",
    "checklist_prior_xray",
    "checklist_red_flag_exception",
    "rider_opd_cover",
    "rider_prior_auth_waiver",
    "rider_no_waiting_period",
    "rider_copay_waiver",
    "formal_pt_completed",
    "clinical_reevaluation_done",
    "arthroscopy_already_planned",
    "hospitalization_linked",
    "within_pre_post_window",
    "inpatient_package_approved",
)

NUMERIC_FIELDS = (
    "age",
    "price",
    "waiting_period_days",
    "deductible_remaining",
    "copay_percent",
    "weeks_conservative_therapy",
)

DATE_FIELDS = ("policy_start_date", "scan_date")

FIELD_LABELS: dict[str, str] = {
    "procedure_code": "Procedure code",
    "policy_start_date": "Policy start date",
    "scan_date": "Scan date",
    "waiting_period_days": "Waiting period (days)",
    "deductible_remaining": "Deductible remaining",
    "copay_percent": "Co-pay percentage",
    "checklist_clinical_indication": "Checklist: clinical indication",
    "checklist_prescription_or_order": "Checklist: written prescription / order",
    "checklist_prior_xray": "Checklist: plain X-ray",
    "checklist_red_flag_exception": "Checklist: acute / red-flag exception",
    "rider_opd_cover": "Employer rider: OPD diagnostic cover",
    "rider_prior_auth_waiver": "Employer rider: prior-auth / wait waiver",
    "rider_no_waiting_period": "Employer rider: day-1 waiting period waiver",
    "rider_copay_waiver": "Employer rider: co-pay waiver",
    "weeks_conservative_therapy": "Weeks of conservative therapy",
    "formal_pt_completed": "Structured PT / supervised exercise",
    "clinical_reevaluation_done": "Clinical re-evaluation after therapy",
    "arthroscopy_already_planned": "Arthroscopy already planned",
    "hospitalization_linked": "24+ hr hospitalization link",
    "within_pre_post_window": "30-day pre / 60-day post window",
    "inpatient_package_approved": "Approved inpatient package",
}

_PLAIN_FAILURE: dict[str, str] = {
    "checklist_clinical_indication": "Knee symptoms or an injury indication were not confirmed on the checklist (routine screening is not covered).",
    "checklist_prescription_or_order": "A written doctor's prescription or imaging order was not confirmed on the checklist.",
    "checklist_prior_xray": "A prior plain X-ray was not completed before the MRI, and no red-flag exception was confirmed.",
    "formal_pt_completed": "Structured physical therapy or supervised exercise has not been completed, and no exception applies.",
    "clinical_reevaluation_done": "No clinical re-evaluation was recorded after conservative therapy, and no exception applies.",
    "arthroscopy_already_planned": "Arthroscopy or ligament surgery is already planned regardless of MRI results, so this scan is excluded.",
    "hospitalization_linked": "This scan is not linked to a 24+ hour hospital admission; standalone outpatient MRI is excluded under this plan.",
    "within_pre_post_window": "This scan falls outside the 30-day pre-admission / 60-day post-discharge window and no OPD rider is active.",
}

_MISSING_SENTINELS = frozenset({"", "none", "null", "nan", "na", "n/a", "unknown"})
_TRUE_STRS = frozenset({"true", "yes", "y", "1", "confirmed"})
_FALSE_STRS = frozenset({"false", "no", "n", "0"})
SUPPORTED_OPERATORS = frozenset({"==", "!=", ">=", "<=", ">", "<", "in", "not_in"})


def _fmt_money_simple(value: float, currency: str) -> str:
    n = round(float(value))
    sign = "-" if n < 0 else ""
    if currency.upper() == "USD":
        return f"{sign}${abs(n):,}"
    s = str(abs(n))
    if len(s) <= 3:
        return f"{sign}₹{s}"
    last3, rest = s[-3:], s[:-3]
    groups = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    return f"{sign}₹{','.join(reversed(groups))},{last3}"


def is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, str):
        return value.strip().lower() in _MISSING_SENTINELS
    return False


def parse_optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value == 1:
            return True
        if value == 0:
            return False
        return None
    text = str(value).strip().lower()
    if text in _TRUE_STRS:
        return True
    if text in _FALSE_STRS:
        return False
    return None


def parse_optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return None
        return float(value)
    text = str(value).strip()
    if not text or text.lower() in _MISSING_SENTINELS:
        return None
    cleaned = (
        text.replace("$", "")
        .replace("₹", "")
        .replace("Rs.", "")
        .replace("INR", "")
        .replace("USD", "")
        .replace(",", "")
        .replace("%", "")
        .strip()
    )
    if not cleaned:
        return None
    try:
        num = float(cleaned)
    except ValueError:
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


def parse_optional_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() in _MISSING_SENTINELS:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def normalize_claim(raw_claim: dict[str, Any], *, mode: str = "us") -> dict[str, Any]:
    claim = dict(raw_claim)
    default_code = "73721" if mode == "us" else "RI106"

    code = claim.get("procedure_code", default_code)
    claim["procedure_code"] = None if is_missing(code) else str(code).strip().upper()

    for key in ("scheme", "payer", "plan", "hospital", "setting", "charge_type", "accreditation", "claim_id", "data_origin"):
        if key in claim:
            val = claim[key]
            claim[key] = None if is_missing(val) else str(val).strip()

    if mode == "us":
        claim["setting"] = (claim.get("setting") or "outpatient").lower()
        claim["charge_type"] = (claim.get("charge_type") or "facility").lower()
        if not claim.get("scheme") and claim.get("payer"):
            claim["scheme"] = claim["payer"]
    else:
        acc = (claim.get("accreditation") or "NABH").lower()
        claim["accreditation"] = "Non-NABH" if "non" in acc else "NABH"

    for key in BOOLEAN_FIELDS:
        claim[key] = parse_optional_bool(claim.get(key)) if key in claim else None

    if "price" not in claim and "price_inr" in claim:
        claim["price"] = claim["price_inr"]
    for key in NUMERIC_FIELDS:
        claim[key] = parse_optional_float(claim.get(key)) if key in claim else None

    for key in DATE_FIELDS:
        raw_d = claim.get(key)
        if isinstance(raw_d, date):
            claim[key] = raw_d.isoformat()
        else:
            parsed = parse_optional_date(raw_d)
            claim[key] = parsed.isoformat() if parsed else None

    return claim


def _eval_operator(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "==":
        if isinstance(expected, bool) or isinstance(actual, bool):
            return isinstance(actual, bool) and isinstance(expected, bool) and actual is expected
        if isinstance(expected, str) and isinstance(actual, str):
            return actual.strip().lower() == expected.strip().lower()
        return actual == expected
    if operator == "!=":
        return not _eval_operator(actual, "==", expected)
    if operator == "in":
        return actual in expected
    if operator == "not_in":
        return actual not in expected
    if isinstance(actual, bool) or isinstance(expected, bool):
        return False
    if operator == ">=":
        return actual >= expected
    if operator == "<=":
        return actual <= expected
    if operator == ">":
        return actual > expected
    if operator == "<":
        return actual < expected
    raise ValueError(f"Unsupported operator: {operator!r}")


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    scheme: str
    field: str
    operator: str
    expected: Any
    actual: Any
    status: str  # MET | WAIVED | NOT_MET | MISSING
    reason: str
    source: str
    source_type: str  # "sourced" | "illustrative"
    detail: str
    waived_by: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CostShareBreakdown:
    available: bool
    currency: str
    billed_amount: float | None
    deductible_remaining: float | None
    deductible_applied: float | None
    after_deductible: float | None
    copay_percent_input: float | None
    copay_percent_effective: float | None
    copay_waived_by_rider: bool
    copay_amount: float | None
    estimated_patient_share: float | None
    estimated_insurer_share: float | None
    formula_text: str | None
    allowed_assumption_note: str | None
    missing_fields: list[str]
    note: str


@dataclass(frozen=True)
class CoverageEvaluation:
    scheme: str
    status: str  # Criteria met | Criteria not met | Information missing
    rule_results: list[RuleResult]
    failed_rules: list[RuleResult]
    missing_rules: list[RuleResult]
    waived_rules: list[RuleResult]
    missing_fields: list[str]
    cost_share: CostShareBreakdown
    checklist_answered: int
    checklist_total: int
    summary: str


def compute_cost_share(claim: dict[str, Any], *, currency: str) -> CostShareBreakdown:
    """Deterministic patient & insurer share estimate with explicit equation."""
    price = claim.get("price")
    ded = claim.get("deductible_remaining")
    copay = claim.get("copay_percent")
    copay_waiver = claim.get("rider_copay_waiver") is True

    missing: list[str] = []
    if price is None:
        missing.append("Billed amount")
    if ded is None:
        missing.append("Deductible remaining")
    if copay is None and not copay_waiver:
        missing.append("Co-pay percentage")

    if missing:
        return CostShareBreakdown(
            available=False,
            currency=currency,
            billed_amount=price,
            deductible_remaining=ded,
            deductible_applied=None,
            after_deductible=None,
            copay_percent_input=copay,
            copay_percent_effective=0.0 if copay_waiver else copay,
            copay_waived_by_rider=copay_waiver,
            copay_amount=None,
            estimated_patient_share=None,
            estimated_insurer_share=None,
            formula_text=None,
            allowed_assumption_note=None,
            missing_fields=missing,
            note="Cannot calculate share — missing: " + ", ".join(missing) + ".",
        )

    eff_copay = 0.0 if copay_waiver else max(0.0, min(100.0, float(copay)))
    insurer_pct = max(0.0, 100.0 - eff_copay)
    ded_applied = round(min(max(0.0, float(price)), max(0.0, float(ded))), 2)
    after_ded = round(max(0.0, float(price) - ded_applied), 2)
    copay_amt = round(after_ded * (eff_copay / 100.0), 2)
    patient_share = round(ded_applied + copay_amt, 2)
    insurer_share = round(max(0.0, float(price) - patient_share), 2)

    p_str = _fmt_money_simple(price, currency)
    d_str = _fmt_money_simple(ded_applied, currency)
    i_str = _fmt_money_simple(insurer_share, currency)
    formula = f"({p_str} − {d_str}) × {insurer_pct:g}% = {i_str}"
    assumption = f"Assumes {p_str} is the allowed amount."
    note = assumption + (" Co-pay waived by employer rider." if copay_waiver else " Estimate only — not a payer guarantee.")

    return CostShareBreakdown(
        available=True,
        currency=currency,
        billed_amount=float(price),
        deductible_remaining=float(ded),
        deductible_applied=ded_applied,
        after_deductible=after_ded,
        copay_percent_input=copay,
        copay_percent_effective=eff_copay,
        copay_waived_by_rider=copay_waiver,
        copay_amount=copay_amt,
        estimated_patient_share=patient_share,
        estimated_insurer_share=insurer_share,
        formula_text=formula,
        allowed_assumption_note=assumption,
        missing_fields=[],
        note=note,
    )


def evaluate_waiting_period_rule(claim: dict[str, Any], scheme: str) -> RuleResult:
    """Illustrative waiting-period check using policy start date, scan date, waiting days & rider."""
    start = parse_optional_date(claim.get("policy_start_date"))
    scan = parse_optional_date(claim.get("scan_date"))
    wait_days = claim.get("waiting_period_days")
    rider_waiver = claim.get("rider_no_waiting_period")
    red_flag = claim.get("checklist_red_flag_exception")

    source = "Illustrative baseline eligibility rule (not tied to a single payer PDF)"
    source_type = "illustrative"
    reason = "The scan must take place on or after the policy start date and after any waiting period ends."

    if rider_waiver is True:
        if start is not None and scan is not None and scan < start:
            return RuleResult(
                rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
                operator=">=", expected="scan >= policy start", actual=f"{scan} < {start}",
                status=RULE_NOT_MET, reason=reason, source=source, source_type=source_type,
                detail=f"The scan ({scan}) happened before the policy started ({start}), so the day-1 waiting-period waiver does not apply.",
            )
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=wait_days, actual="Waived",
            status=RULE_WAIVED, reason=reason, source=source, source_type=source_type,
            detail="Employer rider waives the waiting period for day-1 coverage.",
            waived_by=["Employer rider: day-1 waiting period waiver"],
        )

    missing_names: list[str] = []
    if start is None:
        missing_names.append("Policy start date")
    if scan is None:
        missing_names.append("Scan date")
    if wait_days is None:
        missing_names.append("Waiting period (days)")
    if missing_names:
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=wait_days, actual=None,
            status=RULE_MISSING, reason=reason, source=source, source_type=source_type,
            detail=f"Cannot check waiting period — missing: {', '.join(missing_names)}.",
            missing_fields=missing_names,
        )

    elapsed = (scan - start).days
    req_days = round(wait_days)
    if elapsed < 0:
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=f">= {req_days} days", actual=f"{elapsed} days",
            status=RULE_NOT_MET, reason=reason, source=source, source_type=source_type,
            detail=f"The scan ({scan}) occurred {abs(elapsed)} day(s) before the policy started ({start}).",
        )
    if elapsed >= req_days:
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=f">= {req_days} days", actual=f"{elapsed} days",
            status=RULE_MET, reason=reason, source=source, source_type=source_type,
            detail=f"{elapsed} days passed between policy start ({start}) and scan ({scan}), satisfying the {req_days}-day waiting period.",
        )
    if red_flag is True:
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=f">= {req_days} days", actual=f"{elapsed} days",
            status=RULE_WAIVED, reason=reason, source=source, source_type=source_type,
            detail=f"Only {elapsed} of {req_days} waiting days passed, waived because an acute or emergency red flag was confirmed.",
            waived_by=["Checklist: acute/red-flag exception"],
        )
    if rider_waiver is None:
        return RuleResult(
            rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
            operator=">=", expected=f">= {req_days} days", actual=f"{elapsed} days",
            status=RULE_MISSING, reason=reason, source=source, source_type=source_type,
            detail=f"Only {elapsed} of {req_days} waiting days passed; confirm whether an employer day-1 waiver rider applies.",
            missing_fields=["Employer rider: day-1 waiting period waiver"],
        )
    remaining = req_days - elapsed
    return RuleResult(
        rule_id="POL-WAIT", scheme=scheme, field="waiting_period_days",
        operator=">=", expected=f">= {req_days} days", actual=f"{elapsed} days",
        status=RULE_NOT_MET, reason=reason, source=source, source_type=source_type,
        detail=f"The scan happened {elapsed} days after policy start — {remaining} day(s) short of the {req_days}-day waiting period.",
    )


def _plain_failure_detail(field_name: str, operator: str, expected: Any, actual: Any) -> str:
    if field_name in _PLAIN_FAILURE:
        return _PLAIN_FAILURE[field_name]
    if field_name == "weeks_conservative_therapy":
        act_str = f"{actual:g}" if isinstance(actual, (int, float)) else str(actual)
        return f"Only {act_str} week(s) of conservative therapy recorded; this policy requires at least {expected} weeks."
    if field_name == "procedure_code":
        exp_txt = ", ".join(expected) if isinstance(expected, list) else str(expected)
        return f"Procedure code {actual} is not covered by this rule set (expected {exp_txt})."
    label = FIELD_LABELS.get(field_name, field_name)
    return f"{label} did not satisfy this policy requirement."


def _evaluate_condition(cond: dict[str, Any], claim: dict[str, Any]) -> tuple[str, Any]:
    actual = claim.get(cond["field"])
    if is_missing(actual):
        return RULE_MISSING, None
    return (RULE_MET if _eval_operator(actual, cond["operator"], cond["value"]) else RULE_NOT_MET), actual


def _evaluate_any_of(group: dict[str, Any], claim: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    matched: list[str] = []
    missing_fields: list[str] = []
    for sub in group.get("rules", []):
        s, _ = _evaluate_condition(sub, claim)
        if s == RULE_MET:
            matched.append(sub.get("reason", sub["field"]))
        elif s == RULE_MISSING:
            missing_fields.append(sub["field"])
    if matched:
        return RULE_MET, matched, missing_fields
    if missing_fields:
        return RULE_MISSING, [], missing_fields
    return RULE_NOT_MET, [], []


def evaluate_rule(rule: dict[str, Any], claim: dict[str, Any], default_scheme: str) -> RuleResult:
    rule_id = rule["id"]
    scheme = rule.get("scheme", default_scheme)
    reason = rule["reason"]
    source = rule.get("source") or "Illustrative rule (no source document attached)"
    source_type = rule.get("source_type") or ("illustrative" if "illustrative" in source.lower() else "sourced")

    field_name = rule["field"]
    operator = rule["operator"]
    expected = rule["value"]
    primary_status, actual = _evaluate_condition(rule, claim)
    unless_group = rule.get("unless")

    if primary_status == RULE_MET:
        detail = f"Confirmed ({FIELD_LABELS.get(field_name, field_name)} meets this rule)."
        if field_name == "weeks_conservative_therapy" and isinstance(actual, (int, float)):
            detail = f"{actual:g} week(s) recorded, meeting the {expected}-week minimum."
        elif field_name == "procedure_code":
            detail = f"Procedure code {actual} is in scope."
        return RuleResult(
            rule_id=rule_id, scheme=scheme, field=field_name, operator=operator,
            expected=expected, actual=actual, status=RULE_MET,
            reason=reason, source=source, source_type=source_type, detail=detail,
        )

    if unless_group and unless_group.get("group") == "any_of":
        exc_status, exc_matched, exc_missing = _evaluate_any_of(unless_group, claim)
        if exc_status == RULE_MET:
            return RuleResult(
                rule_id=rule_id, scheme=scheme, field=field_name, operator=operator,
                expected=expected, actual=actual, status=RULE_WAIVED,
                reason=reason, source=source, source_type=source_type,
                detail=f"Waived by exception: {'; '.join(exc_matched)}.",
                waived_by=exc_matched,
            )
        if exc_status == RULE_MISSING:
            missing_list = ([field_name] if primary_status == RULE_MISSING else []) + exc_missing
            labels = [FIELD_LABELS.get(f, f) for f in missing_list]
            return RuleResult(
                rule_id=rule_id, scheme=scheme, field=field_name, operator=operator,
                expected=expected, actual=actual, status=RULE_MISSING,
                reason=reason, source=source, source_type=source_type,
                detail=f"Needs review — please confirm: {', '.join(labels)}.",
                missing_fields=labels,
            )

    if primary_status == RULE_MISSING:
        label = FIELD_LABELS.get(field_name, field_name)
        return RuleResult(
            rule_id=rule_id, scheme=scheme, field=field_name, operator=operator,
            expected=expected, actual=None, status=RULE_MISSING,
            reason=reason, source=source, source_type=source_type,
            detail=f"Missing: {label}.",
            missing_fields=[label],
        )

    return RuleResult(
        rule_id=rule_id, scheme=scheme, field=field_name, operator=operator,
        expected=expected, actual=actual, status=RULE_NOT_MET,
        reason=reason, source=source, source_type=source_type,
        detail=_plain_failure_detail(field_name, operator, expected, actual),
    )


def evaluate_policy(
    policy: dict[str, Any],
    claim: dict[str, Any],
    *,
    mode: str = "us",
    _normalized: bool = False,
) -> CoverageEvaluation:
    normalized = claim if _normalized else normalize_claim(claim, mode=mode)
    scheme = policy["scheme"]
    currency = "USD" if mode == "us" else "INR"

    cost_share = compute_cost_share(normalized, currency=currency)
    # Coverage rules (deductible/co-pay are intentionally kept OUT of coverage rules & comparison!)
    results = [evaluate_rule(rule, normalized, scheme) for rule in policy["rules"]]
    results.append(evaluate_waiting_period_rule(normalized, scheme))

    checklist_keys = (
        "checklist_clinical_indication",
        "checklist_prescription_or_order",
        "checklist_prior_xray",
        "checklist_red_flag_exception",
    )
    answered = sum(1 for k in checklist_keys if normalized.get(k) is not None)

    failed = [r for r in results if r.status == RULE_NOT_MET]
    missing = [r for r in results if r.status == RULE_MISSING]
    waived = [r for r in results if r.status == RULE_WAIVED]

    missing_labels: list[str] = []
    for r in missing:
        for lbl in r.missing_fields:
            if lbl not in missing_labels:
                missing_labels.append(lbl)
    # Surface missing deductible / co-pay as missing benefits info (triggers Umpire's Call without polluting coverage table)
    for m in cost_share.missing_fields:
        if m != "Billed amount" and m not in missing_labels:
            missing_labels.append(m)

    if failed:
        status = COVERAGE_NOT_MET
        summary = f"{len(failed)} rule(s) not met: {', '.join(r.rule_id for r in failed)}"
    elif missing_labels:
        status = COVERAGE_MISSING
        summary = f"Missing: {', '.join(missing_labels)}"
    elif waived:
        status = COVERAGE_MET
        summary = f"All coverage checks satisfied ({len(waived)} waived: {', '.join(r.rule_id for r in waived)})"
    else:
        status = COVERAGE_MET
        summary = f"All {len(results)} coverage checks met"

    return CoverageEvaluation(
        scheme=scheme,
        status=status,
        rule_results=results,
        failed_rules=failed,
        missing_rules=missing,
        waived_rules=waived,
        missing_fields=missing_labels,
        cost_share=cost_share,
        checklist_answered=answered,
        checklist_total=len(checklist_keys),
        summary=summary,
    )


def load_policies(mode: str = "us", policies_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    if mode not in ("us", "india"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'us' or 'india'")
    base = Path(policies_dir) if policies_dir else Path(__file__).resolve().parent.parent / "policies" / mode
    loaded: dict[str, dict[str, Any]] = {}
    for path in sorted(base.glob("*.json")):
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("mode") and data["mode"] != mode:
            raise ValueError(f"Policy {path.name} mode {data['mode']!r} does not match {mode!r}")
        loaded[data["scheme"]] = data

    order = US_SCHEME_ORDER if mode == "us" else INDIA_SCHEME_ORDER
    ordered: dict[str, dict[str, Any]] = {}
    for name in order:
        if name in loaded:
            ordered[name] = loaded.pop(name)
    for name in sorted(loaded):
        ordered[name] = loaded[name]
    return ordered
