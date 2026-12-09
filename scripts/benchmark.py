"""Benchmark real sobre N filas sintéticas variadas con límite explícito de presupuesto.

Ejecuta el pipeline completo con el modelo LLM real, concurrencia limitada y sin caché
de resultados. Registra modelo, configuración, entorno, tasa de éxito/error, tiempo total
de reloj, filas/minuto, tokens y coste estimado en USD/EUR.

Si se interrumpe por límite de presupuesto o rate limit sostenido, reporta el volumen
realmente ejecutado y una proyección separada.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from scripts.generate_synthetic import generate_benchmark_dataset
from src.config_loader import (
    PROJECT_ROOT,
    estimate_cost,
    get_llm_model,
    load_policy,
    load_pricing,
    load_rules,
    resolve_model_pricing,
)
from src.extraction import AnthropicExtractor, Extractor
from src.ingestion import ingest_excel
from src.pipeline import run_pipeline_from_rows
from src.schemas import TokenUsage


def run_benchmark(
    *,
    rows: int = 1000,
    concurrency: int = 8,
    model_id: Optional[str] = None,
    max_budget_usd: float = 4.50,
    batch_size: int = 50,
    seed: int = 20261209,
    output_dir: Optional[Path] = None,
    dataset_path: Optional[Path] = None,
    extractor: Optional[Extractor] = None,
    pricing: Optional[dict] = None,
) -> dict:
    """Ejecuta el benchmark por lotes controlando presupuesto acumulado tras cada lote."""
    resolved_model = model_id or (extractor.model_id if extractor is not None else get_llm_model())
    pricing_cfg = pricing if pricing is not None else load_pricing()
    if max_budget_usd <= 0:
        raise ValueError(f"max_budget_usd debe ser positivo (> 0), recibido: {max_budget_usd}")
    if resolve_model_pricing(resolved_model, pricing_cfg) is None:
        raise ValueError(
            f"El modelo '{resolved_model}' no tiene tarifa configurada en config/pricing.yaml; "
            "se requiere tarifa válida antes de iniciar el benchmark para garantizar el tope de presupuesto."
        )

    rules = load_rules()
    policy = load_policy()

    resolved_dataset_path = dataset_path or generate_benchmark_dataset(n_rows=rows, seed=seed)
    ing = ingest_excel(resolved_dataset_path)
    all_rows = ing.rows[:rows]

    ext = extractor or AnthropicExtractor(
        model_id=resolved_model,
        use_prompt_caching=False,  # sin caché de resultados
    )

    out_dir = output_dir or (PROJECT_ROOT / "runs" / "benchmarks")
    out_dir.mkdir(parents=True, exist_ok=True)

    started_utc = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()

    cumulative_tokens = TokenUsage()
    rows_attempted = 0
    rows_succeeded = 0
    rows_failed = 0
    total_components = 0
    auto_approved = 0
    stopped_reason: Optional[str] = None
    consecutive_failed_batches = 0
    cost_measurement_incomplete = False

    for start_idx in range(0, len(all_rows), batch_size):
        batch = all_rows[start_idx : start_idx + batch_size]
        run_res = run_pipeline_from_rows(
            batch,
            input_name=f"{resolved_dataset_path.name}[{start_idx}:{start_idx + len(batch)}]",
            extractor=ext,
            rules=rules,
            policy=policy,
            pricing=pricing_cfg,
            concurrency=concurrency,
            save_snapshot=False,
        )

        rows_attempted += run_res.rows_attempted
        rows_succeeded += run_res.rows_succeeded
        rows_failed += run_res.rows_failed
        total_components += len(run_res.components)
        auto_approved += sum(1 for c in run_res.components if c.status.value == "RESUELTA")

        cumulative_tokens.input_tokens += run_res.token_usage.input_tokens
        cumulative_tokens.output_tokens += run_res.token_usage.output_tokens
        cumulative_tokens.cache_creation_input_tokens += run_res.token_usage.cache_creation_input_tokens
        cumulative_tokens.cache_read_input_tokens += run_res.token_usage.cache_read_input_tokens
        cumulative_tokens.api_calls += run_res.token_usage.api_calls
        cumulative_tokens.retries += run_res.token_usage.retries
        cumulative_tokens.rows_missing_usage += run_res.token_usage.rows_missing_usage

        batch_cost = estimate_cost(
            run_res.token_usage,
            model_id=resolved_model,
            rows_attempted=run_res.rows_attempted,
            pricing=pricing_cfg,
        )
        batch_usage_missing = run_res.rows_succeeded > 0 and (
            not batch_cost.measured
            or batch_cost.estimated_cost_usd is None
            or run_res.token_usage.rows_missing_usage > 0
        )

        cost_so_far = estimate_cost(
            cumulative_tokens,
            model_id=resolved_model,
            rows_attempted=rows_attempted,
            pricing=pricing_cfg,
        )
        elapsed = time.perf_counter() - t0
        rpm = (rows_attempted / elapsed * 60.0) if elapsed > 0 else 0.0
        cost_display = (
            f"${cost_so_far.estimated_cost_usd:.4f} USD"
            if (not batch_usage_missing and cost_so_far.measured and cost_so_far.estimated_cost_usd is not None)
            else "NO_MEDIDO"
        )
        print(
            f"[Benchmark] {rows_attempted}/{len(all_rows)} filas | "
            f"ok={rows_succeeded} fail={rows_failed} | "
            f"{rpm:.1f} filas/min | coste_est={cost_display}"
        )

        if run_res.rows_succeeded == 0:
            consecutive_failed_batches += 1
            if consecutive_failed_batches >= 2:
                stopped_reason = (
                    "Detenido tras 2 lotes consecutivos con 100% de errores "
                    "(posible fallo de credenciales, cuota o rate limit)."
                )
                break
        else:
            consecutive_failed_batches = 0

        # Control de presupuesto por lote: detener inmediatamente si cualquier lote exitoso
        # carece de telemetría de uso/coste (incluso si lotes anteriores sí reportaron tokens)
        # o si el coste acumulado alcanza el tope configurado.
        if batch_usage_missing:
            cost_measurement_incomplete = True
            missing_detail = (
                f"{run_res.token_usage.rows_missing_usage} fila(s) sin tokens reportados"
                if run_res.token_usage.rows_missing_usage > 0
                else batch_cost.note
            )
            stopped_reason = (
                f"Detenido: la medición de coste dejó de estar disponible en el lote "
                f"[{start_idx}:{start_idx + len(batch)}] ({missing_detail}); "
                f"no se puede garantizar el tope de {max_budget_usd:.2f} USD."
            )
            break
        if rows_succeeded > 0 and (not cost_so_far.measured or cost_so_far.estimated_cost_usd is None):
            cost_measurement_incomplete = True
            stopped_reason = (
                "Detenido: la medición de coste dejó de estar disponible "
                f"({cost_so_far.note}); no se puede garantizar el tope de {max_budget_usd:.2f} USD."
            )
            break
        if cost_so_far.measured and (cost_so_far.estimated_cost_usd or 0.0) >= max_budget_usd:
            stopped_reason = (
                f"Detenido por tope de presupuesto "
                f"({cost_so_far.estimated_cost_usd:.4f} USD >= {max_budget_usd:.2f} USD)."
            )
            break

    wall_seconds = time.perf_counter() - t0
    finished_utc = datetime.now(timezone.utc).isoformat()
    if cost_measurement_incomplete:
        from src.schemas import CostSummary

        final_cost = CostSummary(
            measured=False,
            pricing_version=str(pricing_cfg.get("pricing_version", "")),
            note=f"NO_MEDIDO (telemetría de uso incompleta: {stopped_reason})",
        )
    else:
        final_cost = estimate_cost(
            cumulative_tokens,
            model_id=resolved_model,
            rows_attempted=rows_attempted,
            pricing=pricing_cfg,
        )
    rows_per_minute = (rows_attempted / wall_seconds * 60.0) if wall_seconds > 0 and rows_attempted > 0 else None
    completed_target = (rows_attempted == rows) and (stopped_reason is None)

    projection: Optional[dict] = None
    if not completed_target and rows_attempted > 0:
        factor = rows / rows_attempted
        projection = {
            "note": "PROYECCION SEPARADA (ejecución parcial del volumen objetivo)",
            "projected_rows": rows,
            "projected_wall_seconds": round(wall_seconds * factor, 2),
            "projected_cost_usd": (
                round((final_cost.estimated_cost_usd or 0.0) * factor, 4)
                if final_cost.measured
                else None
            ),
            "projected_cost_eur": (
                round((final_cost.estimated_cost_eur or 0.0) * factor, 4)
                if final_cost.measured
                else None
            ),
        }

    # Extrapolación CFO (20k filas x 25 revisiones; 15-25% tornillería)
    cfo_extrapolation = None
    if final_cost.cost_per_row_eur is not None:
        cpr = final_cost.cost_per_row_eur
        cfo_extrapolation = {
            "cost_per_row_eur": cpr,
            "rows_15pct_75k_eur": round(cpr * 75_000, 2),
            "rows_20pct_100k_eur": round(cpr * 100_000, 2),
            "rows_25pct_125k_eur": round(cpr * 125_000, 2),
            "assumptions": (
                "20.000 filas/MTO x 25 revisiones = 500.000 filas potenciales; "
                "15-25% tornillería = 75.000-125.000 filas. Solo coste estimado de inferencia; "
                "excluye infraestructura y revisión humana."
            ),
        }

    report = {
        "started_at_utc": started_utc,
        "finished_at_utc": finished_utc,
        "completed_target_rows": completed_target,
        "target_rows": rows,
        "rows_attempted": rows_attempted,
        "rows_succeeded": rows_succeeded,
        "rows_failed": rows_failed,
        "success_rate": round(rows_succeeded / rows_attempted, 4) if rows_attempted > 0 else None,
        "total_components_extracted": total_components,
        "auto_approved_components": auto_approved,
        "stopped_reason": stopped_reason,
        "model_id": resolved_model,
        "provider": "anthropic",
        "concurrency": concurrency,
        "prompt_caching": False,
        "seed": seed,
        "environment": {
            "python": platform.python_version(),
            "os": platform.platform(),
        },
        "timings": {
            "wall_seconds": round(wall_seconds, 2),
            "rows_per_minute": round(rows_per_minute, 2) if rows_per_minute is not None else None,
        },
        "token_usage": cumulative_tokens.model_dump(),
        "cost": final_cost.model_dump(),
        "projection_if_incomplete": projection,
        "cfo_extrapolation": cfo_extrapolation,
    }

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_file = out_dir / f"benchmark_{rows}_{ts}.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nResultado del benchmark guardado en: {out_file}")
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark de throughput y coste para MTO Intelligence.")
    parser.add_argument("--rows", type=int, default=1000, help="Número de filas sintéticas a procesar.")
    parser.add_argument("--concurrency", type=int, default=8, help="Concurrencia máxima de hilos.")
    parser.add_argument("--model", type=str, default=None, help="Modelo Anthropic (override .env).")
    parser.add_argument(
        "--max-budget-usd",
        type=float,
        default=4.50,
        help="Tope de seguridad de presupuesto en USD.",
    )
    parser.add_argument("--batch-size", type=int, default=50, help="Tamaño de lote para control de presupuesto.")
    parser.add_argument("--seed", type=int, default=20261209)
    args = parser.parse_args(argv)

    run_benchmark(
        rows=args.rows,
        concurrency=args.concurrency,
        model_id=args.model,
        max_budget_usd=args.max_budget_usd,
        batch_size=args.batch_size,
        seed=args.seed,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
