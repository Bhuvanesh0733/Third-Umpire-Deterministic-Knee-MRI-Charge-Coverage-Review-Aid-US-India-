"""Prepare isolated US (USD) and India (INR) Parquet datasets.

Strict rules:
- Never mixes US and India prices, currencies, or hospitals.
- Every price row requires: hospital, amount, currency, source, date_collected, status.
- Valid statuses: official, written_quote, public_listing, unverified.
- Never invents prices. If ``data/us/raw/us_mrf_prices.csv`` is absent, US processed
  Parquet is created with an empty schema and the missing file is reported clearly.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent

VALID_STATUSES = {"official", "written_quote", "public_listing", "unverified"}
PRICE_CORE_COLUMNS = ["hospital", "amount", "currency", "source", "date_collected", "status"]

US_PATHS = {
    "raw_prices": ROOT_DIR / "data" / "us" / "raw" / "us_mrf_prices.csv",
    "hospitals": ROOT_DIR / "data" / "us" / "raw" / "us_hospitals.csv",
    "processed_prices": ROOT_DIR / "data" / "us" / "processed" / "us_prices.parquet",
    "audit": ROOT_DIR / "data" / "us" / "processed" / "us_audit.json",
    "currency": "USD",
    "valid_codes": {"73721"},
}

INDIA_PATHS = {
    "raw_tariffs": ROOT_DIR / "data" / "india" / "raw" / "official_tariffs_india.csv",
    "raw_quotes": ROOT_DIR / "data" / "india" / "raw" / "india_quotes.csv",
    "hospitals": ROOT_DIR / "data" / "india" / "raw" / "india_hospitals.csv",
    "processed_prices": ROOT_DIR / "data" / "india" / "processed" / "india_prices.parquet",
    "audit": ROOT_DIR / "data" / "india" / "processed" / "india_audit.json",
    "currency": "INR",
    "valid_codes": {"RI106", "RI108"},
}

US_SCHEMA_COLS = [
    "hospital", "procedure_code", "setting", "charge_type", "payer", "plan",
    "amount", "currency", "source", "date_collected", "status",
]

INDIA_SCHEMA_COLS = [
    "hospital", "procedure_code", "accreditation", "scheme",
    "amount", "currency", "source", "date_collected", "status", "rate_kind",
]


def _empty_df(cols: list[str]) -> pd.DataFrame:
    data = {c: pd.Series(dtype="float64" if c == "amount" else "string") for c in cols}
    return pd.DataFrame(data)


def clean_prices_df(
    raw_df: pd.DataFrame,
    *,
    expected_currency: str,
    valid_codes: set[str],
    schema_cols: list[str],
    known_hospitals: set[str] | None = None,
    default_rate_kind: str = "hospital_price",
) -> tuple[pd.DataFrame, dict]:
    """Validate canonical price schema and isolate by currency & procedure codes.

    Note: ``unverified`` rows are KEPT in the audit/table for transparency with
    status ``"unverified"``, and strictly EXCLUDED from verdict/benchmark math.
    """
    total_read = len(raw_df)
    required = set(PRICE_CORE_COLUMNS) | {"procedure_code"}
    missing_cols = required - set(raw_df.columns)
    if missing_cols:
        raise ValueError(f"Price CSV missing required columns: {sorted(missing_cols)}")

    df = raw_df.copy()
    for col in schema_cols:
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].astype(str).str.strip()

    if "rate_kind" in schema_cols:
        df["rate_kind"] = df["rate_kind"].replace("", default_rate_kind)
    df["procedure_code"] = df["procedure_code"].str.upper()
    df["currency"] = df["currency"].str.upper()
    df["status"] = df["status"].str.lower()
    df["raw_amount"] = df["amount"]

    excluded: list[dict] = []

    # 1. Strict currency isolation (never mix USD & INR)
    mask_curr = df["currency"] == expected_currency
    dropped_curr = int((~mask_curr).sum())
    for r in df.loc[~mask_curr].head(5).to_dict(orient="records"):
        excluded.append({"hospital": r["hospital"], "raw_amount": r["raw_amount"], "reason": f"Wrong currency {r['currency']!r} (expected {expected_currency})"})
    df = df.loc[mask_curr].copy()

    # 2. Strict procedure code check
    mask_code = df["procedure_code"].isin(valid_codes)
    dropped_code = int((~mask_code).sum())
    for r in df.loc[~mask_code].head(5).to_dict(orient="records"):
        excluded.append({"hospital": r["hospital"], "raw_amount": r["raw_amount"], "reason": f"Unsupported procedure {r['procedure_code']!r}"})
    df = df.loc[mask_code].copy()

    # 3. Reject percentage / formula text
    mask_pct = df["raw_amount"].str.contains("%|medicare|cghs|cms|formula|opps|approx|tbd", case=False, regex=True)
    dropped_pct = int(mask_pct.sum())
    for r in df.loc[mask_pct].head(5).to_dict(orient="records"):
        excluded.append({"hospital": r["hospital"], "raw_amount": r["raw_amount"], "reason": "Percentage or formula text (must be flat numeric amount)"})
    df = df.loc[~mask_pct].copy()

    # 4. Strict positive numeric amount
    num_str = (
        df["raw_amount"]
        .str.replace("$", "", regex=False)
        .str.replace("₹", "", regex=False)
        .str.replace("Rs.", "", regex=False)
        .str.replace(",", "", regex=False)
        .str.strip()
    )
    df["amount"] = pd.to_numeric(num_str, errors="coerce")
    mask_amt = df["amount"].notna() & (df["amount"] > 0)
    dropped_amt = int((~mask_amt).sum())
    for r in df.loc[~mask_amt].head(5).to_dict(orient="records"):
        excluded.append({"hospital": r["hospital"], "raw_amount": r["raw_amount"], "reason": "Blank, zero, negative, or non-numeric amount"})
    df = df.loc[mask_amt].copy()

    # 5. Require source, date_collected, and valid status (missing/invalid status -> unverified, never dropped silently or trusted)
    bad_status_mask = ~df["status"].isin(VALID_STATUSES)
    coerced_unverified = int(bad_status_mask.sum())
    df.loc[bad_status_mask, "status"] = "unverified"
    missing_meta_mask = (df["source"] == "") | (df["date_collected"] == "")
    coerced_unverified += int((missing_meta_mask & ~bad_status_mask).sum())
    df.loc[missing_meta_mask, "status"] = "unverified"

    # 6. Optional hospital name match check for uploaded local hospital price rows
    dropped_unknown_hosp = 0
    if known_hospitals is not None:
        is_ref = (df["rate_kind"] != "hospital_price") if "rate_kind" in df.columns else False
        mask_ok = df["hospital"].isin(known_hospitals) | is_ref
        dropped_unknown_hosp = int((~mask_ok).sum())
        for r in df.loc[~mask_ok].head(5).to_dict(orient="records"):
            excluded.append({"hospital": r["hospital"], "raw_amount": str(r["amount"]), "reason": "Hospital not in hospitals CSV"})
        df = df.loc[mask_ok].copy()

    # 7. Normalize mode-specific casing
    if "setting" in df.columns:
        df["setting"] = df["setting"].str.lower().replace("", "outpatient")
    if "charge_type" in df.columns:
        df["charge_type"] = df["charge_type"].str.lower().replace("", "facility")
    if "accreditation" in df.columns:
        df["accreditation"] = df["accreditation"].apply(lambda x: "Non-NABH" if "non" in x.lower() else "NABH")
    if "scheme" in df.columns:
        df["scheme"] = df["scheme"].replace("", "All")

    # 8. Deduplicate keeping latest date_collected
    dedup_keys = (
        ["hospital", "procedure_code", "setting", "charge_type", "payer", "plan"]
        if expected_currency == "USD"
        else ["hospital", "procedure_code", "accreditation", "scheme", "rate_kind", "status"]
    )
    before = len(df)
    df = df.sort_values("date_collected", ascending=False).drop_duplicates(subset=dedup_keys, keep="first")
    dropped_dups = before - len(df)

    unverified_count = int((df["status"] == "unverified").sum())
    eligible_count = int((df["status"] != "unverified").sum())

    out_df = df[schema_cols].reset_index(drop=True)
    report = {
        "rows_read": total_read,
        "rows_kept": len(out_df),
        "eligible_for_verdicts": eligible_count,
        "unverified_excluded_from_verdicts": unverified_count,
        "coerced_to_unverified": coerced_unverified,
        "dropped_wrong_currency": dropped_curr,
        "dropped_unsupported_code": dropped_code,
        "dropped_percentage_or_formula": dropped_pct,
        "dropped_invalid_amount": dropped_amt,
        "dropped_unknown_hospital": dropped_unknown_hosp,
        "dropped_duplicates": dropped_dups,
        "excluded_samples": excluded,
    }
    return out_df, report


def prepare_india() -> dict:
    raw_df = pd.read_csv(INDIA_PATHS["raw_tariffs"], dtype=str, keep_default_na=False)
    h_df = pd.read_csv(INDIA_PATHS["hospitals"], dtype=str, keep_default_na=False)
    known = set(h_df["hospital"].str.strip())

    frames = [raw_df]
    if INDIA_PATHS["raw_quotes"].exists():
        frames.append(pd.read_csv(INDIA_PATHS["raw_quotes"], dtype=str, keep_default_na=False))
    combined = pd.concat(frames, ignore_index=True)

    clean_df, report = clean_prices_df(
        combined,
        expected_currency="INR",
        valid_codes=INDIA_PATHS["valid_codes"],
        schema_cols=INDIA_SCHEMA_COLS,
        known_hospitals=known,
    )
    INDIA_PATHS["processed_prices"].parent.mkdir(parents=True, exist_ok=True)
    clean_df.to_parquet(INDIA_PATHS["processed_prices"], index=False)

    audit = {
        "mode": "india",
        "currency": "INR",
        "region": "Coimbatore, Tamil Nadu, India",
        "hospitals_count": len(known),
        "source_files": [str(INDIA_PATHS["raw_tariffs"].relative_to(ROOT_DIR))],
        **report,
    }
    with INDIA_PATHS["audit"].open("w", encoding="utf-8") as fh:
        json.dump(audit, fh, indent=2)
    return audit


def prepare_us() -> dict:
    US_PATHS["processed_prices"].parent.mkdir(parents=True, exist_ok=True)
    h_df = pd.read_csv(US_PATHS["hospitals"], dtype=str, keep_default_na=False) if US_PATHS["hospitals"].exists() else _empty_df(["hospital"])
    known = set(h_df["hospital"].str.strip())

    if US_PATHS["raw_prices"].exists():
        raw_df = pd.read_csv(US_PATHS["raw_prices"], dtype=str, keep_default_na=False)
        clean_df, report = clean_prices_df(
            raw_df,
            expected_currency="USD",
            valid_codes=US_PATHS["valid_codes"],
            schema_cols=US_SCHEMA_COLS,
            known_hospitals=None,  # Allow any real CMS MRF hospital name
        )
        missing_files: list[str] = []
    else:
        clean_df = _empty_df(US_SCHEMA_COLS)
        report = {
            "rows_read": 0,
            "rows_kept": 0,
            "eligible_for_verdicts": 0,
            "unverified_excluded_from_verdicts": 0,
            "note": "No US MRF price CSV found — zero prices invented.",
        }
        missing_files = ["data/us/raw/us_mrf_prices.csv"]

    clean_df.to_parquet(US_PATHS["processed_prices"], index=False)
    audit = {
        "mode": "us",
        "currency": "USD",
        "region": "Greater Chicago, IL, USA (coordinates only until MRF CSV provided)",
        "hospitals_count": len(known),
        "missing_files": missing_files,
        "required_us_columns": US_SCHEMA_COLS,
        **report,
    }
    with US_PATHS["audit"].open("w", encoding="utf-8") as fh:
        json.dump(audit, fh, indent=2)
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description="Build isolated US and India Parquet stores")
    parser.add_argument("--mode", choices=("all", "us", "india"), default="all")
    args = parser.parse_args()

    if args.mode in ("all", "us"):
        u = prepare_us()
        print(f"US store: {u['rows_kept']} rows ({u['eligible_for_verdicts']} eligible, missing={u['missing_files']})")
    if args.mode in ("all", "india"):
        ind = prepare_india()
        print(f"India store: {ind['rows_kept']} rows ({ind['eligible_for_verdicts']} eligible, {ind['unverified_excluded_from_verdicts']} unverified excluded)")


if __name__ == "__main__":
    main()
