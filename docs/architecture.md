# System Architecture · MTO Intelligence

## 1. Design Philosophy: Narrow LLM, Wide Determinism

Industrial Material Take-Off (MTO) spreadsheets combine **unstructured multilingual engineering prose** with **strict deterministic procurement standards**. Treating the entire workflow as an LLM problem introduces silent hallucinations and non-reproducible approvals; treating it purely with regex breaks as soon as an EPC contractor changes phrasing or spreadsheet layout.

MTO Intelligence separates responsibilities strictly:

```mermaid
flowchart LR
    X["Excel MTO (.xlsx)"] --> ING["1. Ingestion<br/>Header alias detection<br/>Row & unit validation"]
    ING --> EXT["2. Single LLM Extractor<br/>Anthropic Structured Outputs<br/>Literal spans + scope only"]
    EXT --> EV["3. Evidence Verifier<br/>Exact column match + offsets<br/>Sibling dedup + mention count"]
    EV --> NORM["4. Deterministic Normalizer<br/>rules.yaml (DIN/ISO/EN/ASTM)<br/>Single-source measure extrap.<br/>Exact quantity arithmetic"]
    NORM --> GATE["5. Policy Gate<br/>Hard catalog rules +<br/>versioned policy.yaml"]
    GATE -->|All checks pass| OK["RESUELTA"]
    GATE -->|Any blocker| REV["REVISION_MANUAL<br/>+ Auditable reasons"]
    OK --> UI["Streamlit Workbench<br/>& Safe 4-sheet Export"]
    REV --> UI
    UI -->|Buyer edit + reason| GATE
    GATE --> SNAP["Immutable Automatic Snapshot"]
    SNAP --> EVAL["1:1 Ground-Truth Evaluator"]
```

| Stage | Engine | Why |
|---|---|---|
| **Ingestion** (`src/ingestion.py`) | Deterministic Python | Detects displaced headers via normalized aliases, preserves raw cells and row order, assigns stable `source_id` independent of `ITEM`, and rejects unauthorized unit conversions (`kg`, `m`). |
| **Literal Extraction** (`src/extraction.py`) | **Single LLM agent** (`AnthropicExtractor`) | Handles multilingual prose, mixed standards, and set segmentation (`0..N` components). Constrained via native Structured Outputs (`client.messages.parse`). Strictly forbidden from converting standards, inferring base metal, extrapolating measures, or computing quantities. |
| **Evidence Verification** (`src/evidence.py`) | Deterministic Python | Verifies every extracted literal verbatim against its cited column, computes character offsets, detects duplicate sibling claims (attributes & multiplicities), and cross-checks deterministic fastener-type mention counts against extracted components. |
| **Normalization & Quantities** (`src/normalization.py`) | Deterministic Python (`config/rules.yaml`) | Applies 25 official DIN→ISO/EN equivalences, 14 strength-class groups (`G1–G14`), 5 canonical types, 7 surface finishes, single-source measure extrapolation inside sets, and exact multiplicity math. |
| **Policy Gate** (`src/validation.py`) | Deterministic Python (`config/policy.yaml`) | Zero invented confidence scores. Enforces hard catalog rules + versioned governance policies. Routes incomplete or ambiguous items to `REVISION_MANUAL` with structured reason codes. |
| **Workbench & Export** (`app.py`, `src/export.py`) | Streamlit + openpyxl | Displays original row cells, sibling components, literal evidence, and normalization trace side-by-side so buyers resolve exceptions without opening Excel. Exports 4 separated sheets with formula-injection escaping. |

---

## 2. Why a Single LLM Agent (Not Multi-Agent)?

Adding a second LLM agent (e.g., an LLM normalizer or an LLM "judge") would:
1. Double API cost and latency per row.
2. Replace auditable, versioned tables (`rules.yaml`, `policy.yaml`) with probabilistic decisions.
3. Create false confidence: an LLM reviewing another LLM's output does not provide formal procurement safety.

Instead, every deterministic control runs in Python in `<1 ms/row`, and the LLM is isolated behind the `Extractor` protocol (`src/extraction.py`) so model or vendor swaps require zero changes to domain logic.

---

## 3. Data Contracts & Immutability

Pydantic v2 contracts (`src/schemas.py`) isolate every stage:
- **`SourceRow`**: raw workbook coordinates, original cell values, validated quantity & physical unit.
- **`LLMRowExtraction` / `RawComponent`**: structured literals (`component`, `row`, or `ambiguous` scope) with typed `LLMRawAttributes` (no arbitrary dicts).
- **`NormalizedComponent`**: 7 canonical attributes explicitly separating missing (`None`), not applicable (`"N/A"` for nut/washer length), verified empty finish (`""`), and ambiguity (`ReviewReason`), plus full `TraceStep` provenance.
- **Audit isolation**:
  - `runs/<run_id>/automatic_snapshot.json` is written once immediately after automated execution and **never mutated**.
  - Human edits and revalidations are appended to `runs/<run_id>/human_edits_audit.jsonl` with `before`, `after`, `author`, `reason`, and UTC timestamp.
  - `src/evaluation.py` refuses to score human-edited runs unless an immutable automatic snapshot is loaded.

---

## 4. Safety Controls & Failure Modes

| Risk | Mitigation | Residual Limitation |
|---|---|---|
| **Prompt injection in Excel cells** | Cells wrapped inside `<mto_row><column>...</column></mto_row>` as untrusted data. | Monitor unusual extraction anomalies in production telemetry. |
| **Hallucinated attribute or component** | Verbatim literal check against cited column + deterministic mention-count contrast. | Literal presence does not eliminate 100% of semantic cross-component misassignments; mitigated further by scope and sibling-duplicate checks. |
| **Duplicate multiplicity doubling quantities** | Sibling multiplicity offset deduplication (`evidence.py`) blocks shared tokens such as `W/2`. | Requires buyer review when source phrasing is genuinely ambiguous. |
| **Silent base-metal inference** | `is_known_quality_or_standard()` rejects grades/standards inside `material`; provisional policy blocks missing base metal. | Automated coverage stays conservative until Procurement signs off on a material derivation table. |
| **API / schema failures** | Bounded concurrency (`ThreadPoolExecutor`), timeout, exponential backoff on transient errors only, per-row isolation (`RowIncident`). | Partial rows are never auto-approved; remaining rows complete in original order. |
| **Excel Formula Injection** | `sanitize_excel_value()` escapes leading `=`, `+`, `-`, `@`, `\t`, `\r` on export. | Read-side preserves uncached formula text safely via dual openpyxl load. |

---

## 5. Roadmap to Production

This prototype is designed as a self-contained local workbench. Moving to an enterprise EPC deployment requires:
1. **Policy Governance Sign-Off**: formalize the 6 open policies in `config/policy.yaml` (`propuesta` → `confirmada`) with Procurement and Engineering.
2. **Adjudicated Benchmark & Human Baseline**: build a multi-buyer adjudicated evaluation set to measure inter-annotator disagreement and current human error rate before fixing production approval thresholds.
3. **Shadow-Mode Pilot**: run in parallel with buyers on live MTO revisions, calibrating Policy Gate strictness against observed incident cost and review time-to-resolve (TTR).
4. **ERP & Material Master Integration**: connect resolved components to the corporate material master for SKU matching/deduplication, revision diffing across MTO versions, and RFQ draft generation.
5. **Enterprise Platform Hardening**: PostgreSQL-backed audit store, SSO/RBAC, OpenTelemetry observability, queue-based workers for 20k-row workbooks, and prompt/policy versioned rollouts with rollback.
