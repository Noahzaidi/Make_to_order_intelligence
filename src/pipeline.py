"""Orquestador del pipeline vertical de extremo a extremo.

Flujo:
  Excel MTO -> Ingesta -> Agente extractor LLM -> Verificación de evidencia
  -> Normalización y cantidades -> Policy Gate -> Snapshot automático inmutable.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Optional, Union

from src.config_loader import (
    PROJECT_ROOT,
    estimate_cost,
    load_policy,
    load_pricing,
    load_rules,
)
from src.evidence import verify_row_extraction
from src.extraction import AnthropicExtractor, Extractor
from src.ingestion import IngestionResult, ingest_excel
from src.normalization import normalize_row_components
from src.schemas import (
    HumanEdit,
    NormalizedComponent,
    ReviewReasonCode,
    RowExtractionResult,
    RowIncident,
    RunResult,
    RunTimings,
    SourceRow,
    TokenUsage,
)
from src.validation import evaluate_policy_gate, update_set_readiness


def _new_run_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"run_{ts}_{uuid.uuid4().hex[:6]}"


def run_pipeline_from_rows(
    source_rows: list[SourceRow],
    *,
    input_name: str,
    extractor: Optional[Extractor] = None,
    rules: Optional[dict[str, Any]] = None,
    policy: Optional[dict[str, Any]] = None,
    pricing: Optional[dict[str, Any]] = None,
    concurrency: Optional[int] = None,
    save_snapshot: bool = True,
    runs_dir: Optional[Path] = None,
    progress_callback: Optional[Callable[[int, int, SourceRow, RowExtractionResult], None]] = None,
    ingestion_seconds: float = 0.0,
) -> RunResult:
    """Ejecuta el pipeline completo sobre una lista de SourceRow ya ingeridas."""
    rules_cfg = rules or load_rules()
    policy_cfg = policy or load_policy()
    pricing_cfg = pricing or load_pricing()
    ext = extractor or AnthropicExtractor()
    eff_concurrency = int(
        concurrency if concurrency is not None else os.getenv("MTO_CONCURRENCY", "5")
    )

    started_utc = datetime.now(timezone.utc).isoformat()
    wall_start = time.perf_counter()

    # 1. Extracción (único agente LLM por fila)
    ext_start = time.perf_counter()
    extractions = ext.extract_rows(
        source_rows,
        concurrency=eff_concurrency,
        progress_callback=progress_callback,
    )
    extraction_seconds = time.perf_counter() - ext_start

    # 2. Verificación de evidencia + Normalización + Policy Gate (100% determinista)
    proc_start = time.perf_counter()
    all_components: list[NormalizedComponent] = []
    incidents: list[RowIncident] = []
    token_usage = TokenUsage()
    rows_succeeded = 0
    rows_failed = 0

    for row, extraction in zip(source_rows, extractions):
        token_usage.input_tokens += extraction.input_tokens
        token_usage.output_tokens += extraction.output_tokens
        token_usage.cache_creation_input_tokens += extraction.cache_creation_input_tokens
        token_usage.cache_read_input_tokens += extraction.cache_read_input_tokens
        token_usage.reasoning_tokens += extraction.reasoning_tokens
        token_usage.api_calls += 1 + extraction.retries_used
        token_usage.retries += extraction.retries_used

        if extraction.failed:
            rows_failed += 1
            incidents.append(
                RowIncident(
                    source_id=row.source_id,
                    sheet=row.sheet,
                    row_number=row.row_number,
                    item=row.item,
                    code=ReviewReasonCode.EXTRACTION_FAILED,
                    message=extraction.error_message or "Fallo en la extracción LLM.",
                    raw_cells=row.raw_cells,
                )
            )
            continue

        rows_succeeded += 1
        row_has_text = bool(
            row.descripcion.strip() or row.material_col.strip() or row.medida_col.strip()
        )
        row_total_tokens = (
            extraction.input_tokens
            + extraction.output_tokens
            + extraction.cache_creation_input_tokens
            + extraction.cache_read_input_tokens
        )
        if row_has_text and row_total_tokens == 0:
            token_usage.rows_missing_usage += 1

        # Verificar evidencia literal y composición del set
        verify_row_extraction(row, extraction, rules_cfg)

        if len(extraction.components) == 0:
            incidents.append(
                RowIncident(
                    source_id=row.source_id,
                    sheet=row.sheet,
                    row_number=row.row_number,
                    item=row.item,
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    message=(
                        "0 componentes detectados en la fila. "
                        + "; ".join(extraction.composition_notes)
                    ).strip(),
                    raw_cells=row.raw_cells,
                )
            )
            continue

        if extraction.composition_uncertain:
            incidents.append(
                RowIncident(
                    source_id=row.source_id,
                    sheet=row.sheet,
                    row_number=row.row_number,
                    item=row.item,
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    message="Incertidumbre de composición del set: "
                    + "; ".join(extraction.composition_notes),
                    raw_cells=row.raw_cells,
                )
            )

        if row.ingestion_errors:
            incidents.append(
                RowIncident(
                    source_id=row.source_id,
                    sheet=row.sheet,
                    row_number=row.row_number,
                    item=row.item,
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    message="Errores de ingesta en la fila: " + "; ".join(row.ingestion_errors),
                    raw_cells=row.raw_cells,
                )
            )

        # Normalización determinista y cálculo de cantidades
        normalized_comps = normalize_row_components(row, extraction, rules_cfg, policy_cfg)

        # Evaluación del Policy Gate
        for comp in normalized_comps:
            evaluate_policy_gate(comp, rules_cfg, policy_cfg)
            all_components.append(comp)

    # Marcar set_ready a nivel de fila de origen
    update_set_readiness(all_components, incidents)
    processing_seconds = time.perf_counter() - proc_start

    total_wall = ingestion_seconds + (time.perf_counter() - wall_start)
    finished_utc = datetime.now(timezone.utc).isoformat()
    rows_per_min = (len(source_rows) / total_wall * 60.0) if total_wall > 0 and source_rows else None

    cost_summary = estimate_cost(
        token_usage,
        model_id=ext.model_id,
        rows_attempted=len(source_rows),
        pricing=pricing_cfg,
    )

    run_id = _new_run_id()
    result = RunResult(
        run_id=run_id,
        input_file=input_name,
        model_id=ext.model_id,
        provider=ext.provider,
        policy_version=str(policy_cfg.get("policy_version", "unknown")),
        rules_version=str(rules_cfg.get("rules_version", "unknown")),
        source_rows=source_rows,
        components=all_components,
        row_incidents=incidents,
        timings=RunTimings(
            started_at_utc=started_utc,
            finished_at_utc=finished_utc,
            total_wall_seconds=round(total_wall, 4),
            ingestion_seconds=round(ingestion_seconds, 4),
            extraction_seconds=round(extraction_seconds, 4),
            processing_seconds=round(processing_seconds, 4),
            rows_per_minute=round(rows_per_min, 2) if rows_per_min is not None else None,
        ),
        token_usage=token_usage,
        cost=cost_summary,
        rows_attempted=len(source_rows),
        rows_succeeded=rows_succeeded,
        rows_failed=rows_failed,
    )

    if save_snapshot:
        base_runs = runs_dir or (PROJECT_ROOT / "runs")
        run_folder = base_runs / run_id
        run_folder.mkdir(parents=True, exist_ok=True)
        snap_path = run_folder / "automatic_snapshot.json"
        result.automatic_snapshot_path = str(snap_path)
        snap_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")

    return result


def run_pipeline_from_excel(
    source: Union[str, Path, bytes, BinaryIO],
    *,
    input_name: Optional[str] = None,
    sheet_name: Optional[str] = None,
    extractor: Optional[Extractor] = None,
    rules: Optional[dict[str, Any]] = None,
    policy: Optional[dict[str, Any]] = None,
    pricing: Optional[dict[str, Any]] = None,
    concurrency: Optional[int] = None,
    save_snapshot: bool = True,
    runs_dir: Optional[Path] = None,
    progress_callback: Optional[Callable[[int, int, SourceRow, RowExtractionResult], None]] = None,
) -> tuple[IngestionResult, RunResult]:
    """Ingiere un Excel MTO y ejecuta el pipeline completo devolviendo (IngestionResult, RunResult)."""
    t0 = time.perf_counter()
    ing = ingest_excel(source, sheet_name=sheet_name)
    ing_s = time.perf_counter() - t0
    name = input_name or (str(source) if isinstance(source, (str, Path)) else "uploaded.xlsx")
    run_res = run_pipeline_from_rows(
        ing.rows,
        input_name=name,
        extractor=extractor,
        rules=rules,
        policy=policy,
        pricing=pricing,
        concurrency=concurrency,
        save_snapshot=save_snapshot,
        runs_dir=runs_dir,
        progress_callback=progress_callback,
        ingestion_seconds=ing_s,
    )
    return ing, run_res


def append_human_edit_audit(
    run_id: str,
    component_id: str,
    edit: HumanEdit,
    runs_dir: Optional[Path] = None,
) -> Path:
    """Persiste cada edición humana en un archivo JSONL separado del snapshot automático."""
    base_runs = runs_dir or (PROJECT_ROOT / "runs")
    run_folder = base_runs / run_id
    run_folder.mkdir(parents=True, exist_ok=True)
    audit_path = run_folder / "human_edits_audit.jsonl"
    record = {
        "run_id": run_id,
        "component_id": component_id,
        "edit": edit.model_dump(),
    }
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return audit_path
