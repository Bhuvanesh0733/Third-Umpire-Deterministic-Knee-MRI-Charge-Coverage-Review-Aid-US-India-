# Third Umpire — Deterministic Medical Charge Review Aid

A local, offline, zero-LLM decision review aid for knee MRI without contrast with **strictly isolated US (main demo) and India (Coimbatore extension) modes**.

**Disclaimer:** Review aid only — cannot approve, deny, or guarantee claims.

---

## Quick Start

```powershell
# 1. Install dependencies (if needed)
pip install -r requirements.txt

# 2. Rebuild isolated US and India Parquet stores + simulated claim test files
python scripts/prepare_data.py --mode all
python scripts/generate_claims.py

# 3. Run the automated test suite
python -m pytest -v

# 4. Launch locally (opens http://127.0.0.1:8000)
python run.py
```

---

## Data Modes (Never Mixed)

| Mode | Currency | Procedure Code(s) | Policies / Schemes | Loaded Price Data |
|---|---|---|---|---|
| **US · USD** *(main demo)* | USD (`$`) | CPT `73721` | Insurer A (Aetna CPB 0171 → Aetna / Commercial), Insurer B (eviCore MSK → Cigna / Commercial), Insurer C (Carelon Extremity → Blue Cross Blue Shield / PPO) | **53 official CMS v3.0.0 flat-dollar MRF rows** across 15 Chicago/IL hospitals (`outpatient`, `facility`) — every payer/plan slice has `n ≥ 9` |
| **India · INR** *(Coimbatore extension)* | INR (`₹`) | CGHS `RI106` (single knee), `RI108` (both knees) | CGHS, CMCHIS (Tamil Nadu), Retail Health (IRDAI baseline) | Official MoHFW CGHS reference rates (checked 2026-12-24), 2 CGHS empanelment rates, 1 public listing (Shanthi Social Services), 2 legacy `unverified` rows excluded from verdicts |

### Loaded Real US MRF Slices (`data/us/raw/us_mrf_prices.csv`)

Every US row is an `official` flat-dollar negotiated rate extracted from hospital-published CMS machine-readable files (no invented prices, no coerced percentages):

| Payer | Plan | Setting / Charge Type | `n` | Min | Median | Max |
|---|---|---|---:|---:|---:|---:|
| Aetna | Commercial | outpatient / facility | 11 | $366.07 | $1,661.00 | $1,661.00 |
| Blue Cross Blue Shield | PPO | outpatient / facility | 14 | $529.37 | $1,763.20 | $1,843.20 |
| Cigna | Commercial | outpatient / facility | 10 | $1,096.00 | $1,096.00 | $1,109.00 |
| UnitedHealthcare | Commercial Core Navigate | outpatient / facility | 9 | $1,280.00 | $1,280.00 | $1,280.00 |
| UnitedHealthcare | HMO | outpatient / facility | 9 | $1,480.00 | $1,480.00 | $1,480.00 |

Hospitals include 9 Advocate Health sites (including **Advocate Christ Medical Center**), 5 Endeavor Health sites, and **UI Health (University of Illinois Hospital)**. If you remove `us_mrf_prices.csv` or switch to an unloaded slice (such as `inpatient` or `professional`), the UI shows **`Price not assessed: no data`**, hides the empty map chart, shows why hospitals were skipped, and displays a simplified `"No US prices loaded. Upload a price file"` notice with required column names behind **Details**.

---

## Reliability Guarantees Implemented

1. **Canonical Price Schema & Statuses**: Every price stores `hospital`, `amount`, `currency`, `source`, `date_collected`, and `status` (`official`, `written_quote`, `public_listing`, or `unverified`). **Unverified rows are excluded from every verdict, benchmark, and map pin.**
2. **Separated Top Results & No-Data Verdict**: Every review clearly shows **`Coverage: met / not met / missing information`** and **`Price: fair / high / not assessed`** at the top. With zero comparable prices, the headline says **`Price not assessed: no data`** (distinct from **Umpire's Call**).
3. **Clear Cost-Share Formula**: Displays **`Estimated insurer share`** alongside the exact arithmetic (e.g. `($1,200 − $250) × 80% = $760`) and the note `Assumes $1,200 is the allowed amount.` Deductible and co-pay are kept out of the coverage comparison table.
4. **India `< 8` Comparable Prices**: Shows **no percentile**. Compares the billed charge against the matching CGHS reference rate (**NABH**: ₹3,000 `RI106` / ₹4,000 `RI108`; **Non-NABH**: ₹2,550 `RI106` / ₹3,400 `RI108`), reporting exact rupee difference and percentage above/below. Explicitly states CGHS is a reference, **not a cap on private hospitals** — exceeding CGHS alone returns **Umpire's Call**, never **Flagged**.
5. **Plain-English Rules & Provenance**: Failed rules read in plain English. Every rule displays its source or an **`illustrative`** badge (e.g., `POL-WAIT`, `CGHS-04`). Built-in presets and batch CSVs are labelled `simulated_claim`.
6. **Whole-Number Chart Ticks & Hidden Empty Maps**: Batch bar charts compute clean integer ticks (never fractional or uneven ticks). When zero hospitals have eligible prices for a slice, **Home & Away** hides the empty map canvas and expands the skipped-hospitals table showing why each hospital was skipped.
7. **Single-Scan Batch Performance**: `evaluate_batch()` calls `store.load_all_benchmarks()` once (one DuckDB Parquet scan) and binds policies once per batch.

---

## Measured 10,000-Claim Batch Timings (Uninstrumented)

Measured locally on Python 3.14 / DuckDB 2.0.1 (`evaluate_batch` over 10,000 simulated claims):

| Mode | Total Time | Prices Load (1 scan) | Rules Bind | Evaluation | Throughput | Avg / Claim |
|---|---:|---:|---:|---:|---:|---:|
| **US · USD** (`n=10,000`) | `1,147.5 ms` | `45.44 ms` | `0.01 ms` | `1,102.0 ms` | `8,715 claims/s` | `0.1147 ms` |
| **India · INR** (`n=10,000`) | `925.7 ms` | `17.27 ms` | `0.01 ms` | `908.5 ms` | `10,802 claims/s` | `0.0926 ms` |

---

## How to Run Tests & Lint

```powershell
# Full unit, real-MRF, policy, isolation, map, single-scan batch, API & concurrency tests
python -m pytest -v

# Linter check
ruff check server.py run.py src scripts tests
```

Latest run: **31 passed, 1 warning** (upstream Starlette `anyio.abc.BlockingPortal` deprecation) · Ruff: **All checks passed!**

---

## Project Layout

```text
Third Umpire/
├── run.py                          # Launches Uvicorn on http://127.0.0.1:8000
├── server.py                       # FastAPI REST API (strict US / India isolation)
├── web/                            # Calm editorial light UI (zero external CDNs)
│   ├── index.html
│   ├── styles.css
│   ├── charts.js
│   └── app.js
├── policies/
│   ├── us/                         # insurer_a.json, insurer_b.json, insurer_c.json
│   └── india/                      # cghs.json, cmchis.json, retail_irdai.json
├── data/
│   ├── us/{raw,processed}/         # us_mrf_prices.csv (53 rows), us_hospitals.csv (15 sites), simulated_us_claims.csv, us_prices.parquet
│   └── india/{raw,processed}/      # india_hospitals.csv, official_tariffs_india.csv, india_prices.parquet
├── src/
│   ├── rules_engine.py             # Checklist, waiting-period, cost share formula, plain-English rules, source_type
│   ├── data_store.py               # Thread-safe DuckDB MarketStore with single-scan load_all_benchmarks()
│   ├── verdict.py                  # Single compute_verdict(), top_labels(), Switch & profiled Batch runner
│   └── home_and_away.py            # Offline Plotly map reusing exact verdict logic (figure=None when empty)
├── scripts/
│   ├── prepare_data.py             # Validates & builds isolated US/India Parquet stores
│   └── generate_claims.py          # Generates clearly tagged simulated_claim test CSVs
└── tests/
    └── test_third_umpire.py
```
