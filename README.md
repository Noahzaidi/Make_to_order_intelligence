# MTO Intelligence · Industrial Fastener Normalization Engine

> **[Leer en Español](README.es.md)** · **Python 3.11+ · Anthropic Structured Outputs · Deterministic Policy Gate · Streamlit Workbench**

**MTO Intelligence** is an end-to-end prototype for EPC (Engineering, Procurement, and Construction) procurement teams that ingests raw bolting Material Take-Off (MTO) spreadsheets, decomposes multi-item fastener sets into individual purchasable SKUs, extracts and normalizes 7 technical attributes, enforces an auditable Policy Gate (`RESUELTA` vs `REVISION_MANUAL`), and provides a human-in-the-loop review workbench with safe Excel export.

---

## Why This Exists

In EPC projects, engineering MTOs arrive with inconsistent columns, mixed Spanish/English descriptions, non-standard abbreviations, and combined fastener assemblies (e.g., *stud bolt + 2 hex nuts + 2 washers* written in a single prose line). Before issuing RFQs, buyers spend ~90 seconds per clean row splitting sets and normalizing standards across up to 20,000 rows and 25 revisions.

The error cost is sharply asymmetric:
- **False approval (wrong material/grade/quantity):** 3–8 weeks of project delay and rework.
- **Unnecessary manual review:** erodes time savings and clogs the procurement queue.

MTO Intelligence solves this with a **single-agent hybrid architecture**: one constrained LLM extracts exact verbatim literals and scopes, while all standard equivalences, set extrapolations, quantity math, and purchase-readiness decisions execute deterministically in Python.

---

## Architecture

```mermaid
flowchart TD
    A["Raw Excel MTO (.xlsx)"] --> B["src/ingestion.py<br/>Header alias detection & unit checks"]
    B --> C["src/extraction.py<br/>Single LLM agent (Anthropic Structured Outputs)"]
    C --> D["src/evidence.py<br/>Verbatim literal, offset & mention-count checks"]
    D --> E["src/normalization.py<br/>rules.yaml (DIN/ISO/EN/ASTM) & quantities"]
    E --> F["src/validation.py<br/>Deterministic Policy Gate (policy.yaml)"]
    F -->|All checks satisfied| G["RESUELTA"]
    F -->|Missing data / ambiguity / policy| H["REVISION_MANUAL"]
    G --> I["app.py · Streamlit Workbench & src/export.py"]
    H --> I
    I -->|Buyer edit + audit log| F
    F --> K["Immutable Automatic Snapshot (.json)"]
    K --> L["src/evaluation.py · 1:1 Ground-Truth Evaluator"]
```

- **Zero invented confidence scores:** a line reaches `RESUELTA` only when every applicable catalog rule and versioned governance policy passes.
- **Provider-agnostic adapter:** `Extractor` protocol isolates Anthropic SDK calls behind `AnthropicExtractor`, enabling model/vendor swaps via `.env` without modifying domain logic.
- **Full deep-dive:** see [docs/architecture.md](docs/architecture.md).

---

## Key Capabilities

- **Resilient Excel Ingestion (`src/ingestion.py`):** detects displaced header rows via normalized multilingual aliases, preserves original cell text and row order, generates stable `source_id` independent of `ITEM`, and rejects unauthorized physical unit conversions.
- **Set Decomposition & 7-Attribute Normalization (`config/rules.yaml`, `src/normalization.py`):**
  - `Nombre` (5 canonical types: `TORNILLO`, `TUERCA`, `ARANDELA`, `VARILLA ROSCADA`, `ESPARRAGO`).
  - `Material` (explicit base metal only; deterministically rejects grades/standards placed inside the `MATERIAL` column).
  - `Calidad` (14 equivalence groups `G1–G14`, nut-only enforcement for `8`/`10`, and marked external ASTM grades like `B7`/`2H`).
  - `Medida` (metric `M` and imperial `"` preserved without cross-conversion; strict single-source extrapolation inside sets).
  - `Longitud` (numeric + unit separated; `N/A` for nuts and washers).
  - `Norma` (25 DIN→ISO/EN equivalences including `DIN 934 → ISO 4032`, `DIN 125 → ISO 7089`, `DIN 6923 → EN 1661`; unlisted DIN standards such as `DIN 975` preserved).
  - `Acabado` (7 canonical finishes; verified absence `""` is valid and non-blocking, distinct from ambiguous set-level scope).
- **Buyer Review Workbench (`app.py`):** 3-tab Spanish UI (`Procesamiento`, `Materiales y revisión`, `Evaluación`) showing full source row cells, sibling set components, attribute-level literal evidence, normalization trace, and live revalidation with immutable automatic snapshot preservation.
- **Safe Excel Export (`src/export.py`):** 4 separated sheets (`Resueltas`, `Revision_manual`, `Incidencias`, `Traza`) with incomplete-set warnings, policy/rules version tracking, and Excel formula-injection sanitization (`=`, `+`, `-`, `@`).
- **Independent Evaluation & Budget-Guarded Benchmark (`src/evaluation.py`, `scripts/benchmark.py`):** order-independent 1:1 per-row alignment, exact numerators/denominators (`N/A` on zero denominator), per-attribute accuracy breakdown, real token-based EUR cost estimation, and CFO scalability extrapolation.

---

## Measured Benchmarks (`claude-haiku-5-5`, Policy `v0.1.0-provisional`)

All measurements below were captured against the live Anthropic API on `2026-12-09` with `thinking={"type": "disabled"}`, `max_tokens=4096`, no result caching, dated pricing (`config/pricing.yaml`), and ECB reference FX (`1 EUR = 1.0846 USD`, `2026-12-08`):

| Run | Rows / Components | Row Automation KPI | Auto-Approval Precision | Critical Error Rate | 1:1 Alignment | Quantity Accuracy | Est. Inference Cost / Row | Throughput |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Synthetic Functional Suite** (`functional_rows.xlsx`)* | 8 / 9 | **87.50%** (7/8) | **100.00%** (8/8) | **0.00%** (0/8) | 100.00% (9/9) | 100.00% (9/9) | `0.000620 EUR` | 69.06 rows/min (`c=5`) |
| **1,000-Row Synthetic Benchmark** (no cache) | 1,000 / 1,661 | `N/A` *(throughput run)* | `N/A` *(throughput run)* | `N/A` | 100.0% API success (0 failures, 0 retries) | — | **`0.000713 EUR`** | **174.51 rows/min** (`343.82 s`, `c=10`) |

*\*The 8th row in `functional_rows.xlsx` is an intentional negative control (`RULE_VIOLATION`: strength class `8` on a bolt), correctly routed to `REVISION_MANUAL`. All 7 normalized attributes achieved 100.00% (9/9) accuracy.*

**CFO Inference Cost Extrapolation** (20,000 rows/MTO × 25 revisions = 500,000 potential rows; 15–25% bolting scope = 75,000–125,000 rows):
- **75,000 rows (15%):** `53.48 EUR`
- **100,000 rows (20%):** `71.30 EUR` *(vs. 2,500 theoretical manual hours at 90 s/clean row; 1,750 gross hours at 70% row automation)*
- **125,000 rows (25%):** `89.12 EUR`
- *Scope note: estimated LLM inference cost only (excludes infrastructure and human exception review); not a realized net savings claim.*

---

## Quickstart

Requires **Python 3.11+** (tested on Python 3.12).

### 1. Create a virtual environment & install dependencies

**Windows (PowerShell):**
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment variables

Copy `.env.example` to `.env` and set your Anthropic API key:
```dotenv
MTO_LLM_PROVIDER=anthropic
MTO_LLM_MODEL=claude-haiku-5-5
ANTHROPIC_API_KEY=sk-ant-...
MTO_CONCURRENCY=5
MTO_TIMEOUT_S=45
MTO_MAX_RETRIES=2
MTO_MAX_TOKENS=4096
MTO_THINKING_MODE=disabled
```

---

## Usage & Commands

```bash
# 1. Offline unit & Streamlit smoke test suite (no network, zero API cost — 164 tests)
python -m pytest -q

# 2. Live Anthropic integration tests (requires ANTHROPIC_API_KEY in .env)
python -m pytest -q -m integration

# 3. Launch the local procurement workbench UI
streamlit run app.py

# 4. Run independent ground-truth evaluation (live or against a saved snapshot)
python -m scripts.evaluate \
  --input data/synthetic/functional_rows.xlsx \
  --ground-truth data/synthetic/functional_ground_truth.json

python -m scripts.evaluate \
  --snapshot runs/<run_id>/automatic_snapshot.json \
  --ground-truth data/synthetic/functional_ground_truth.json

# 5. Run a reproducible budget-guarded 1,000-row benchmark
python -m scripts.benchmark --rows 1000 --concurrency 10 --max-budget-usd 4.50
```

---

## Repository Structure

```text
mto-intelligence/
  app.py                          # Streamlit 3-tab procurement workbench
  pyproject.toml                  # Project metadata, pytest & ruff configuration
  requirements.txt                # Runtime & test dependencies
  .github/workflows/ci.yml        # Automated offline CI (Python 3.11 & 3.12)
  src/
    schemas.py                    # Pydantic v2 contracts (source, LLM, normalized, audit, run)
    config_loader.py              # YAML loaders, env resolution & token cost calculator
    ingestion.py                  # Header alias detection, order preservation & unit checks
    extraction.py                 # Extractor protocol, AnthropicExtractor & FakeExtractor
    evidence.py                   # Verbatim literal verification, offsets & mention contrast
    normalization.py              # Deterministic rules engine, measure extrapolation & math
    validation.py                 # Policy Gate & human edit revalidation with audit trail
    pipeline.py                   # Pipeline orchestrator, immutable snapshots & audit JSONL
    evaluation.py                 # 1:1 per-row alignment & full KPI/attribute reporting
    export.py                     # 4-sheet Excel export with formula-injection protection
  config/
    rules.yaml                    # Canonical bolting specification tables (v1.0.0)
    policy.yaml                   # Versioned governance policies (v0.1.0-provisional)
    pricing.yaml                  # Dated Anthropic token rates & ECB FX reference
  data/
    synthetic/                    # Reproducible demo fixtures (functional_rows.xlsx + GT)
    private/                      # Gitignored local directory for proprietary MTO workbooks
  scripts/
    generate_synthetic.py         # Seeded synthetic fixture & benchmark generator
    evaluate.py                   # Ground-truth evaluation CLI
    benchmark.py                  # Budget-guarded live benchmark CLI
  tests/                          # 164 offline unit/UI tests + live integration suite
  docs/
    architecture.md               # System design, safety controls & production roadmap
```

---

## Governance & Scope Boundaries

- **Provisional Governance Policies:** `config/policy.yaml` (`v0.1.0-provisional`, status `propuesta`) captures 6 open procurement policy decisions (missing base metal, missing standard, unitless lengths, set-level finishes, missing secondary multiplicities, and nut grade coherence) using safety-first defaults until signed off by Procurement.
- **Intentionally Out of Scope for Prototype:** non-bolting material families, multi-revision diffing, vendor sourcing/RFQ dispatch, ERP/material-master matching, authentication, database persistence, RAG/vector DBs, and cloud deployment.
- **Data Privacy:** `data/private/`, `.env`, `runs/`, and generated 1,000-row benchmark workbooks are excluded via `.gitignore`. Never commit proprietary MTO spreadsheets or API keys.
