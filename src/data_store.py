"""Isolated, thread-safe DuckDB price store for US (USD) and India (INR).

Reliability & performance guarantees:
- Strict US vs India isolation: never mixes prices, currencies, hospitals, or rules.
- Every price carries: hospital, amount, currency, source, date_collected, status.
- ``status = "unverified"`` rows are ALWAYS excluded from verdicts & benchmarks.
- Separates ``POS_NO_DATA`` (n = 0) from ``POS_TOO_FEW`` (0 < n < min_prices).
- India mode with < 8 comparable eligible prices: NO percentile; compares against
  matching CGHS reference (NABH / Non-NABH) with exact amount & %, states CGHS is
  a reference (not a private-hospital cap), and maps exceeding it to Umpire's Call.
- ``load_all_benchmarks()`` loads Parquet ONCE per batch for high-throughput runs.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from scripts.prepare_data import (
    INDIA_PATHS,
    INDIA_SCHEMA_COLS,
    US_PATHS,
    US_SCHEMA_COLS,
    clean_prices_df,
)

ELIGIBLE_STATUSES = ("official", "written_quote", "public_listing")

POS_BELOW_P_WARN = "Below watch percentile"
POS_BETWEEN_P = "Watch percentile band"
POS_ABOVE_P_FLAG = "Above flag percentile"
POS_NO_DATA = "No price data"
POS_TOO_FEW = "Too few comparable prices"
POS_AT_OR_BELOW_REF = "At or below CGHS reference"
POS_ABOVE_REF = "Above CGHS reference"
POS_MISSING_PRICE = "Missing price"
POS_MISSING_BENCH = "No reference benchmark"

CGHS_NON_CAP_NOTE = "CGHS is a government reference rate, not a cap on private hospitals. Exceeding it alone returns Umpire's Call, not Flagged."


def format_money(value: float | None, currency: str) -> str:
    if value is None:
        return "N/A"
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


def _ordinal(value: float) -> str:
    n = round(value)
    suffix = "th" if 10 <= (n % 100) <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


@dataclass(frozen=True)
class PriceBenchmark:
    mode: str  # "us" | "india"
    currency: str  # "USD" | "INR"
    method: str  # "peer_percentiles" | "india_cghs_reference" | "no_data" | "too_few_prices" | "unavailable"
    procedure_code: str
    peer_count: int
    unverified_excluded_count: int
    min_prices_required: int
    sufficient_data: bool
    warn_percentile: float
    flag_percentile: float
    peer_prices: np.ndarray
    median_price: float | None
    p_warn: float | None
    p_flag: float | None
    reference_rate: float | None
    reference_label: str | None
    reference_source: str | None
    reference_date: str | None
    non_cap_note: str | None
    source_summary: str
    date_range: str | None


@dataclass(frozen=True)
class PriceComparison:
    claim_price: float | None
    currency: str
    position: str
    percentile_rank: float | None
    delta_amount: float | None
    delta_percent: float | None
    benchmark: PriceBenchmark
    peer_rows: list[dict[str, Any]]
    explanation: str


def _build_peer_benchmark(
    *,
    mode: str,
    currency: str,
    procedure_code: str,
    elig_df: pd.DataFrame,
    unv_cnt: int,
    warn_percentile: float,
    flag_percentile: float,
    min_prices: int,
) -> tuple[PriceBenchmark, list[dict[str, Any]]]:
    n = len(elig_df)
    rows = elig_df.sort_values("amount").to_dict(orient="records") if n else []
    date_range = f"{elig_df['date_collected'].min()} to {elig_df['date_collected'].max()}" if n else None
    arr = np.sort(elig_df["amount"].to_numpy(dtype=float))
    bm = PriceBenchmark(
        mode=mode,
        currency=currency,
        method="peer_percentiles",
        procedure_code=procedure_code,
        peer_count=n,
        unverified_excluded_count=unv_cnt,
        min_prices_required=min_prices,
        sufficient_data=True,
        warn_percentile=warn_percentile,
        flag_percentile=flag_percentile,
        peer_prices=arr,
        median_price=float(np.median(arr)),
        p_warn=round(float(np.percentile(arr, warn_percentile, method="linear")), 2),
        p_flag=round(float(np.percentile(arr, flag_percentile, method="linear")), 2),
        reference_rate=None,
        reference_label=None,
        reference_source=None,
        reference_date=None,
        non_cap_note=None,
        source_summary=f"{n} eligible {currency} price rows (excluding {unv_cnt} unverified)",
        date_range=date_range,
    )
    return bm, rows


def compare_price_to_benchmark(
    claim_price: float | None,
    benchmark: PriceBenchmark,
    peer_rows: list[dict[str, Any]] | None = None,
) -> PriceComparison:
    rows = peer_rows or []
    cur = benchmark.currency
    if claim_price is None:
        return PriceComparison(
            claim_price=None, currency=cur, position=POS_MISSING_PRICE,
            percentile_rank=None, delta_amount=None, delta_percent=None,
            benchmark=benchmark, peer_rows=rows,
            explanation=f"Billed {cur} amount is missing; price cannot be evaluated.",
        )

    if benchmark.sufficient_data and benchmark.p_warn is not None and benchmark.p_flag is not None:
        arr = benchmark.peer_prices
        rank = float(round(np.searchsorted(arr, claim_price, side="right") / arr.size * 100.0))
        wp, fp = round(benchmark.warn_percentile), round(benchmark.flag_percentile)

        if claim_price < benchmark.p_warn:
            pos = POS_BELOW_P_WARN
            exp = (
                f"{format_money(claim_price, cur)} is below P{wp} ({format_money(benchmark.p_warn, cur)}) "
                f"across n={benchmark.peer_count} eligible prices (approx. {_ordinal(rank)} percentile)."
            )
        elif claim_price <= benchmark.p_flag:
            pos = POS_BETWEEN_P
            exp = (
                f"{format_money(claim_price, cur)} is between P{wp} ({format_money(benchmark.p_warn, cur)}) "
                f"and P{fp} ({format_money(benchmark.p_flag, cur)}) across n={benchmark.peer_count} eligible prices "
                f"(approx. {_ordinal(rank)} percentile)."
            )
        else:
            pos = POS_ABOVE_P_FLAG
            exp = (
                f"{format_money(claim_price, cur)} exceeds P{fp} ({format_money(benchmark.p_flag, cur)}) "
                f"across n={benchmark.peer_count} eligible prices (approx. {_ordinal(rank)} percentile)."
            )
        if benchmark.unverified_excluded_count:
            exp += f" ({benchmark.unverified_excluded_count} unverified row(s) excluded.)"
        return PriceComparison(
            claim_price=claim_price, currency=cur, position=pos,
            percentile_rank=rank, delta_amount=None, delta_percent=None,
            benchmark=benchmark, peer_rows=rows, explanation=exp,
        )

    if benchmark.mode == "india" and benchmark.reference_rate is not None:
        ref = benchmark.reference_rate
        delta = round(claim_price - ref, 2)
        pct = round((delta / ref) * 100.0, 1)
        sign_str = "+" if delta > 0 else ""
        if delta <= 0:
            pos = POS_AT_OR_BELOW_REF
            rel = f"{format_money(abs(delta), cur)} ({abs(pct):.1f}%) below" if delta < 0 else "equal to (0.0%)"
        else:
            pos = POS_ABOVE_REF
            rel = f"{sign_str}{format_money(delta, cur)} ({sign_str}{pct:.1f}%) above"
        exp = (
            f"Only n={benchmark.peer_count} eligible local price(s) (minimum {benchmark.min_prices_required} needed for percentiles). "
            f"Compared with {benchmark.reference_label} ({format_money(ref, cur)}): {format_money(claim_price, cur)} is {rel}. "
            f"{CGHS_NON_CAP_NOTE}"
        )
        return PriceComparison(
            claim_price=claim_price, currency=cur, position=pos,
            percentile_rank=None, delta_amount=delta, delta_percent=pct,
            benchmark=benchmark, peer_rows=rows, explanation=exp,
        )

    if benchmark.peer_count == 0:
        return PriceComparison(
            claim_price=claim_price, currency=cur, position=POS_NO_DATA,
            percentile_rank=None, delta_amount=None, delta_percent=None,
            benchmark=benchmark, peer_rows=rows,
            explanation="No comparable hospital prices are loaded for this slice. Upload a price CSV in Data & Rules.",
        )

    return PriceComparison(
        claim_price=claim_price, currency=cur, position=POS_TOO_FEW,
        percentile_rank=None, delta_amount=None, delta_percent=None,
        benchmark=benchmark, peer_rows=rows,
        explanation=(
            f"Only n={benchmark.peer_count} eligible comparable price(s) available "
            f"(minimum {benchmark.min_prices_required} required before calculating percentiles)."
        ),
    )


class MarketStore:
    """Thread-safe DuckDB store strictly isolated to one mode ('us' or 'india')."""

    def __init__(
        self,
        mode: str,
        *,
        prices_path: str | Path | None = None,
        hospitals_path: str | Path | None = None,
        audit_path: str | Path | None = None,
    ):
        if mode not in ("us", "india"):
            raise ValueError(f"Unsupported mode {mode!r}")
        self.mode = mode
        cfg = US_PATHS if mode == "us" else INDIA_PATHS
        self.currency = cfg["currency"]
        self.valid_codes = cfg["valid_codes"]
        self.schema_cols = US_SCHEMA_COLS if mode == "us" else INDIA_SCHEMA_COLS
        self.raw_prices_path: Path = cfg["raw_prices"] if mode == "us" else cfg["raw_tariffs"]
        self._bundled_prices_path = Path(prices_path) if prices_path else cfg["processed_prices"]
        self._on_readonly_serverless = bool(os.environ.get("VERCEL")) and prices_path is None
        self._writable_prices_path = (
            Path(tempfile.gettempdir()) / "third_umpire" / f"{mode}_prices.parquet"
            if self._on_readonly_serverless
            else self._bundled_prices_path
        )
        self.prices_path = (
            self._writable_prices_path
            if self._on_readonly_serverless and self._writable_prices_path.exists()
            else self._bundled_prices_path
        )
        self.hospitals_path = Path(hospitals_path) if hospitals_path else cfg["hospitals"]
        self.audit_path = Path(audit_path) if audit_path else cfg["audit"]
        self._prices_sql = self.prices_path.as_posix().replace("'", "''")
        self._conn = duckdb.connect(database=":memory:")
        self._lock = threading.Lock()

    def _fetchdf(self, sql: str, params: list[Any] | None = None) -> pd.DataFrame:
        with self._lock:
            if not self.prices_path.exists():
                return pd.DataFrame(columns=self.schema_cols)
            cur = self._conn.cursor()
            try:
                return cur.execute(sql, params or []).df()
            finally:
                cur.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def load_hospitals_df(self) -> pd.DataFrame:
        if not self.hospitals_path.exists():
            return pd.DataFrame(columns=["hospital", "latitude", "longitude", "coord_source", "date_checked"])
        return pd.read_csv(self.hospitals_path, dtype=str, keep_default_na=False)

    def load_audit(self) -> dict[str, Any]:
        if self.audit_path.exists():
            with self.audit_path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        return {}

    def get_all_prices_df(self) -> pd.DataFrame:
        return self._fetchdf(f"SELECT * FROM read_parquet('{self._prices_sql}')")

    def get_missing_files(self) -> list[dict[str, Any]]:
        missing: list[dict[str, Any]] = []
        if self.mode == "us":
            df = self.get_all_prices_df()
            if not self.raw_prices_path.exists() and df.empty:
                missing.append({
                    "path": "data/us/raw/us_mrf_prices.csv",
                    "reason": "No US prices loaded. Upload a price file.",
                    "required_columns": US_SCHEMA_COLS,
                })
            if not self.hospitals_path.exists():
                missing.append({
                    "path": "data/us/raw/us_hospitals.csv",
                    "reason": "US hospital coordinates CSV is missing.",
                    "required_columns": ["hospital", "latitude", "longitude", "coord_source", "date_checked"],
                })
        return missing

    def get_summary(self) -> dict[str, Any]:
        df = self.get_all_prices_df()
        total = len(df)
        eligible = int(df["status"].isin(ELIGIBLE_STATUSES).sum()) if total else 0
        unverified = int((df["status"] == "unverified").sum()) if total else 0
        return {
            "mode": self.mode,
            "currency": self.currency,
            "total_price_rows": total,
            "eligible_price_rows": eligible,
            "unverified_rows": unverified,
            "hospitals": len(self.load_hospitals_df()),
            "missing_files": self.get_missing_files(),
        }

    def list_plans(
        self,
        *,
        payer: str,
        procedure_code: str = "73721",
        setting: str = "outpatient",
        charge_type: str = "facility",
    ) -> list[str]:
        if self.mode != "us":
            return []
        df = self._fetchdf(
            f"""
            SELECT DISTINCT plan FROM read_parquet('{self._prices_sql}')
            WHERE payer = ?
              AND procedure_code = ?
              AND lower(setting) = lower(?)
              AND lower(charge_type) = lower(?)
              AND currency = 'USD'
            ORDER BY plan
            """,
            [payer, procedure_code, setting, charge_type],
        )
        return df["plan"].dropna().tolist() if not df.empty else []

    def get_cghs_reference(self, procedure_code: str, accreditation: str) -> dict[str, Any] | None:
        if self.mode != "india":
            return None
        df = self._fetchdf(
            f"""
            SELECT amount, source, date_collected, status
            FROM read_parquet('{self._prices_sql}')
            WHERE currency = 'INR'
              AND rate_kind = 'cghs_reference'
              AND status IN ('official', 'written_quote', 'public_listing')
              AND procedure_code = ?
              AND lower(accreditation) = lower(?)
            ORDER BY date_collected DESC
            LIMIT 1
            """,
            [procedure_code, accreditation],
        )
        if df.empty:
            return None
        r = df.iloc[0]
        return {
            "amount": float(r["amount"]),
            "source": str(r["source"]),
            "date_collected": str(r["date_collected"]),
            "status": str(r["status"]),
        }

    def get_comparable_rows(
        self,
        *,
        procedure_code: str,
        setting: str = "outpatient",
        charge_type: str = "facility",
        payer: str | None = None,
        plan: str | None = None,
        accreditation: str = "NABH",
    ) -> tuple[pd.DataFrame, int]:
        if self.mode == "us":
            sql = f"""
                SELECT * FROM read_parquet('{self._prices_sql}')
                WHERE currency = 'USD'
                  AND procedure_code = ?
                  AND lower(setting) = lower(?)
                  AND lower(charge_type) = lower(?)
            """
            params: list[Any] = [procedure_code, setting, charge_type]
            if payer:
                sql += " AND payer = ?"
                params.append(payer)
            if plan:
                sql += " AND plan = ?"
                params.append(plan)
            all_df = self._fetchdf(sql, params)
        else:
            all_df = self._fetchdf(
                f"""
                SELECT * FROM read_parquet('{self._prices_sql}')
                WHERE currency = 'INR'
                  AND rate_kind = 'hospital_price'
                  AND procedure_code = ?
                  AND lower(accreditation) = lower(?)
                """,
                [procedure_code, accreditation],
            )
        if all_df.empty:
            return all_df, 0
        return all_df[all_df["status"].isin(ELIGIBLE_STATUSES)].copy(), int((all_df["status"] == "unverified").sum())

    def _empty_fallback_benchmark(
        self,
        *,
        procedure_code: str,
        accreditation: str,
        n: int,
        unv_cnt: int,
        warn_percentile: float,
        flag_percentile: float,
        min_prices: int,
        cghs_ref: dict[str, Any] | None,
        date_range: str | None,
    ) -> PriceBenchmark:
        if self.mode == "india" and cghs_ref is not None:
            return PriceBenchmark(
                mode="india", currency="INR", method="india_cghs_reference",
                procedure_code=procedure_code, peer_count=n,
                unverified_excluded_count=unv_cnt, min_prices_required=min_prices,
                sufficient_data=False, warn_percentile=warn_percentile, flag_percentile=flag_percentile,
                peer_prices=np.array([], dtype=float), median_price=None, p_warn=None, p_flag=None,
                reference_rate=cghs_ref["amount"],
                reference_label=f"CGHS {procedure_code} {accreditation} reference",
                reference_source=cghs_ref["source"], reference_date=cghs_ref["date_collected"],
                non_cap_note=CGHS_NON_CAP_NOTE, source_summary=cghs_ref["source"], date_range=cghs_ref["date_collected"],
            )
        method = "no_data" if n == 0 else "too_few_prices"
        return PriceBenchmark(
            mode=self.mode, currency=self.currency, method=method,
            procedure_code=procedure_code, peer_count=n,
            unverified_excluded_count=unv_cnt, min_prices_required=min_prices,
            sufficient_data=False, warn_percentile=warn_percentile, flag_percentile=flag_percentile,
            peer_prices=np.array([], dtype=float), median_price=None, p_warn=None, p_flag=None,
            reference_rate=None, reference_label=None, reference_source=None, reference_date=None,
            non_cap_note=CGHS_NON_CAP_NOTE if self.mode == "india" else None,
            source_summary=(
                "No comparable prices loaded" if n == 0
                else f"Only {n} eligible {self.currency} price(s); minimum {min_prices} required"
            ),
            date_range=date_range,
        )

    def get_benchmark(
        self,
        *,
        procedure_code: str,
        setting: str = "outpatient",
        charge_type: str = "facility",
        payer: str | None = None,
        plan: str | None = None,
        accreditation: str = "NABH",
        warn_percentile: float = 75.0,
        flag_percentile: float = 90.0,
        min_prices: int = 8,
    ) -> tuple[PriceBenchmark, list[dict[str, Any]]]:
        elig_df, unv_cnt = self.get_comparable_rows(
            procedure_code=procedure_code, setting=setting, charge_type=charge_type,
            payer=payer, plan=plan, accreditation=accreditation,
        )
        n = len(elig_df)
        if n >= min_prices:
            return _build_peer_benchmark(
                mode=self.mode, currency=self.currency, procedure_code=procedure_code,
                elig_df=elig_df, unv_cnt=unv_cnt,
                warn_percentile=warn_percentile, flag_percentile=flag_percentile, min_prices=min_prices,
            )
        rows = elig_df.sort_values("amount").to_dict(orient="records") if n else []
        date_range = f"{elig_df['date_collected'].min()} to {elig_df['date_collected'].max()}" if n else None
        cghs_ref = self.get_cghs_reference(procedure_code, accreditation) if self.mode == "india" else None
        bm = self._empty_fallback_benchmark(
            procedure_code=procedure_code, accreditation=accreditation, n=n, unv_cnt=unv_cnt,
            warn_percentile=warn_percentile, flag_percentile=flag_percentile,
            min_prices=min_prices, cghs_ref=cghs_ref, date_range=date_range,
        )
        return bm, rows

    def load_all_benchmarks(
        self,
        *,
        warn_percentile: float = 75.0,
        flag_percentile: float = 90.0,
        min_prices: int = 8,
    ) -> dict[tuple, PriceBenchmark]:
        """Single DuckDB Parquet scan per batch — returns precomputed slice benchmarks."""
        df = self.get_all_prices_df()
        table: dict[tuple, PriceBenchmark] = {}
        if df.empty:
            return table

        if self.mode == "us":
            sub = df[df["currency"] == "USD"]
            for (code, setting, ct, payer, plan), grp in sub.groupby(
                ["procedure_code", "setting", "charge_type", "payer", "plan"], sort=False
            ):
                elig = grp[grp["status"].isin(ELIGIBLE_STATUSES)]
                unv = int((grp["status"] == "unverified").sum())
                key = (str(code).upper(), str(setting).lower(), str(ct).lower(), str(payer), str(plan))
                if len(elig) >= min_prices:
                    table[key] = _build_peer_benchmark(
                        mode="us", currency="USD", procedure_code=str(code).upper(),
                        elig_df=elig, unv_cnt=unv, warn_percentile=warn_percentile,
                        flag_percentile=flag_percentile, min_prices=min_prices,
                    )[0]
                else:
                    dr = f"{elig['date_collected'].min()} to {elig['date_collected'].max()}" if len(elig) else None
                    table[key] = self._empty_fallback_benchmark(
                        procedure_code=str(code).upper(), accreditation="NABH", n=len(elig), unv_cnt=unv,
                        warn_percentile=warn_percentile, flag_percentile=flag_percentile,
                        min_prices=min_prices, cghs_ref=None, date_range=dr,
                    )
        else:
            sub = df[df["currency"] == "INR"]
            refs_df = sub[(sub["rate_kind"] == "cghs_reference") & sub["status"].isin(ELIGIBLE_STATUSES)]
            hosp_df = sub[sub["rate_kind"] == "hospital_price"]
            refs: dict[tuple[str, str], dict[str, Any]] = {}
            for row in refs_df.sort_values("date_collected", ascending=False).to_dict(orient="records"):
                rkey = (str(row["procedure_code"]).upper(), "Non-NABH" if "non" in str(row["accreditation"]).lower() else "NABH")
                refs.setdefault(rkey, {
                    "amount": float(row["amount"]),
                    "source": str(row["source"]),
                    "date_collected": str(row["date_collected"]),
                })
            for code in self.valid_codes:
                for acc in ("NABH", "Non-NABH"):
                    grp = hosp_df[
                        (hosp_df["procedure_code"].str.upper() == code)
                        & (hosp_df["accreditation"].apply(lambda x: "Non-NABH" if "non" in str(x).lower() else "NABH") == acc)
                    ]
                    elig = grp[grp["status"].isin(ELIGIBLE_STATUSES)]
                    unv = int((grp["status"] == "unverified").sum())
                    key = (code, acc)
                    if len(elig) >= min_prices:
                        table[key] = _build_peer_benchmark(
                            mode="india", currency="INR", procedure_code=code,
                            elig_df=elig, unv_cnt=unv, warn_percentile=warn_percentile,
                            flag_percentile=flag_percentile, min_prices=min_prices,
                        )[0]
                    else:
                        dr = f"{elig['date_collected'].min()} to {elig['date_collected'].max()}" if len(elig) else None
                        table[key] = self._empty_fallback_benchmark(
                            procedure_code=code, accreditation=acc, n=len(elig), unv_cnt=unv,
                            warn_percentile=warn_percentile, flag_percentile=flag_percentile,
                            min_prices=min_prices, cghs_ref=refs.get(key), date_range=dr,
                        )
        return table

    def ingest_uploaded_prices(self, raw_df: pd.DataFrame) -> dict[str, Any]:
        h_df = self.load_hospitals_df()
        known = set(h_df["hospital"].str.strip()) if (self.mode == "india" and not h_df.empty) else None
        clean_new, report = clean_prices_df(
            raw_df, expected_currency=self.currency, valid_codes=self.valid_codes,
            schema_cols=self.schema_cols, known_hospitals=known, default_rate_kind="hospital_price",
        )
        with self._lock:
            if self.mode == "india":
                existing = pd.read_parquet(self.prices_path) if self.prices_path.exists() else pd.DataFrame(columns=self.schema_cols)
                refs = existing[existing["rate_kind"] != "hospital_price"] if not existing.empty else existing
                merged = pd.concat([refs, clean_new], ignore_index=True)
            else:
                merged = clean_new
            self._writable_prices_path.parent.mkdir(parents=True, exist_ok=True)
            merged.to_parquet(self._writable_prices_path, index=False)
            self.prices_path = self._writable_prices_path
            self._prices_sql = self.prices_path.as_posix().replace("'", "''")
        return report

    def reset_uploaded_prices(self) -> None:
        from scripts.prepare_data import prepare_india, prepare_us

        with self._lock:
            if self._on_readonly_serverless:
                if self._writable_prices_path.exists():
                    self._writable_prices_path.unlink()
                self.prices_path = self._bundled_prices_path
                self._prices_sql = self.prices_path.as_posix().replace("'", "''")
                return
            if self.mode == "india":
                prepare_india()
            else:
                prepare_us()
