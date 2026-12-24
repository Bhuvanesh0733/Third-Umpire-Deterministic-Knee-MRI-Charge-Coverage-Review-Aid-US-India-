# Third Umpire

**Deterministic medical charge & coverage review aid for knee MRI without contrast — built for speed, auditability, and isolated US & India deployments.**

| Real US Rates | Hospitals Mapped | 10,000-Claim Batch | Runtime AI Cost | Quality Gates |
|---:|---:|---:|---:|---|
| **53 official MRF rows** | **15 Chicago/IL + 9 Coimbatore** | **~1.15 s (US) · ~0.93 s (India)** | **$0 (Zero LLM)** | **31/31 tests · Ruff clean** |

Third Umpire evaluates billed charges against structured insurer policies and real hospital price transparency data—returning clear, repeatable decisions (**Fair**, **Umpire's Call**, **Flagged**, or **Price not assessed: no data**) with full plain-English rule traces. Every verdict is reproducible down to the exact dollar, day, and source document.

---

## Core Capabilities

- **Dual-Output Decisions at a Glance** — Every review surfaces **`Coverage: met / not met / missing information`** and **`Price: fair / high / not assessed`** alongside the headline verdict.
- **Real US Hospital MRF Pricing (`US · USD`)** — Powered by 53 official CMS v3.0.0 flat-dollar negotiated rates for CPT `73721` (`outpatient`, `facility`) across 15 Chicago-area hospitals, including **Advocate Christ Medical Center**, Endeavor Health, and UI Health. Every payer/plan slice has `n ≥ 9`.
- **Coimbatore Reference Pricing (`India · INR`)** — Strictly isolated extension for CGHS `RI106` (single knee) and `RI108` (both knees), benchmarking local charges against MoHFW CGHS reference rates (NABH & Non-NABH) with exact rupee and percentage variance—never relying on distorted small-sample percentiles.
- **Side-by-Side Insurer Comparison (*Switch Umpire*)** — Runs one claim through all three insurers/schemes in parallel using the exact same verdict engine and highlights every policy disagreement.
- **Offline Geospatial Map (*Home & Away*)** — Plots hospitals by verdict color, shape, and text label using local Plotly.js (zero external CDNs or geocoding APIs), with straight-line distance and price deltas from the selected hospital. Automatically hides empty maps and explains skipped hospitals.
- **Exact Cost-Share Arithmetic** — Displays **`Estimated insurer share`** with the explicit formula (e.g., `($1,200 − $250) × 80% = $760`) and allowed-amount assumption, cleanly separated from coverage rules.
- **Plain-English Rule Audit & Source Provenance** — Every policy, waiting-period, rider, and reviewer-confirmed checklist check reports its plain-English outcome alongside its source document (or an explicit `illustrative` tag).
- **Single-Scan High-Throughput Batch Engine** — Evaluates 10,000 claims in ~1 second using one DuckDB Parquet scan per batch, complete with whole-number SVG charts, filtering, and CSV export.
- **Data Integrity Guardrails** — Enforces canonical schema validation (`hospital, amount, currency, source, date_collected, status`), keeps US and India modes strictly isolated, and excludes `unverified` rows from verdicts.

---

## Loaded US Market Data (`CPT 73721 · Outpatient Facility`)

All US prices in `data/us/raw/us_mrf_prices.csv` are official flat-dollar negotiated rates extracted directly from hospital-published CMS machine-readable files:

| Payer | Plan | Hospitals (`n`) | Min | Median | Max |
|---|---|---:|---:|---:|---:|
| Aetna | Commercial | 11 | $366.07 | $1,661.00 | $1,661.00 |
| Blue Cross Blue Shield | PPO | 14 | $529.37 | $1,763.20 | $1,843.20 |
| Cigna | Commercial | 10 | $1,096.00 | $1,096.00 | $1,109.00 |
| UnitedHealthcare | Commercial Core Navigate | 9 | $1,280.00 | $1,280.00 | $1,280.00 |
| UnitedHealthcare | HMO | 9 | $1,480.00 | $1,480.00 | $1,480.00 |

Default showcase claim (`Advocate Christ Medical Center`, `$1,200`, 4 weeks therapy, PT pending) produces a real three-way split:
- **Insurer A (`Aetna / Commercial`)** → **Fair** (`met` / `fair`)
- **Insurer B (`Cigna / Commercial`)** → **Flagged** (`not met` / `high`)
- **Insurer C (`Blue Cross Blue Shield / PPO`)** → **Umpire's Call** (`missing information` / `fair`)

---

## Benchmark Performance (10,000 Claims)

Single DuckDB Parquet scan + single policy bind per batch (`Python 3.14` · `DuckDB 2.0.1`):

| Mode | Total Time | Prices Load | Rules Bind | Evaluation | Throughput | Avg / Claim |
|---|---:|---:|---:|---:|---:|---:|
| **US · USD** (`n = 10,000`) | **1,147.5 ms** | 45.44 ms | 0.01 ms | 1,102.0 ms | **8,715 claims/s** | 0.115 ms |
| **India · INR** (`n = 10,000`) | **925.7 ms** | 17.27 ms | 0.01 ms | 908.5 ms | **10,802 claims/s** | 0.093 ms |

---

## Quick Start

```powershell
# Install dependencies
pip install -r requirements.txt

# Rebuild US & India Parquet stores and simulated test claims
python scripts/prepare_data.py --mode all
python scripts/generate_claims.py

# Launch locally at http://127.0.0.1:8000
python run.py
```

### Run Tests & Lint

```powershell
python -m pytest -v
ruff check server.py run.py src scripts tests
```

---

## Deploy to Vercel

Third Umpire is configured for **zero-config FastAPI deployment on Vercel**:
- `public/vendor/plotly.min.js` serves Plotly from Vercel's CDN at `/vendor/plotly.min.js` with zero external dependencies.
- `GZipMiddleware` compresses API responses for fast loads.
- Price CSV uploads automatically write to `/tmp/third_umpire/` in serverless environments.
- `.vercelignore` excludes tests, caches, and local launchers.

Push the repository to GitHub, import it at [vercel.com/new](https://vercel.com/new), leave the detected **FastAPI** preset defaults, and click **Deploy**.

---

## Project Layout

```text
Third Umpire/
├── run.py                          # Local Uvicorn launcher (http://127.0.0.1:8000)
├── server.py                       # FastAPI REST API + GZip + isolated US/India endpoints
├── public/vendor/plotly.min.js     # Self-hosted Plotly.js asset for offline & CDN serving
├── web/                            # Editorial light UI (HTML, CSS, SVG charts, vanilla JS)
├── policies/
│   ├── us/                         # Insurer A, B, C JSON policy rules
│   └── india/                      # CGHS, CMCHIS (TN), Retail Health (IRDAI) JSON rules
├── data/
│   ├── us/{raw,processed}/         # 53 real CMS MRF rows, 15 hospitals, Parquet store
│   └── india/{raw,processed}/      # CGHS rates, 9 Coimbatore hospitals, Parquet store
├── src/
│   ├── rules_engine.py             # Deterministic rules, waiting period, riders, cost-share math
│   ├── data_store.py               # Thread-safe DuckDB MarketStore with single-scan batch loader
│   ├── verdict.py                  # Authoritative verdict matrix, Switch & Batch engine
│   └── home_and_away.py            # Offline Plotly map reusing exact verdict logic
├── scripts/
│   ├── prepare_data.py             # Schema validator & Parquet builder
│   └── generate_claims.py          # Tagged simulated_claim generator for tests & benchmarks
└── tests/
    └── test_third_umpire.py        # 31 automated tests (data, rules, map, batch, API, concurrency)
```

---

## Scope

Third Umpire is a deterministic **review aid** designed to support human claims review; final adjudication remains with the payer or hospital. Preset and batch test records are tagged `simulated_claim` to separate test cases from real hospital price data.
