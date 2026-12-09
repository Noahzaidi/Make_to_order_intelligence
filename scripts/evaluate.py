"""CLI de evaluación independiente contra ground truth manual.

Uso:
  python -m scripts.evaluate --input data/synthetic/functional_rows.xlsx --ground-truth data/synthetic/functional_ground_truth.json
  python -m scripts.evaluate --snapshot runs/<run_id>/automatic_snapshot.json --ground-truth data/synthetic/functional_ground_truth.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from src.config_loader import get_llm_model
from src.evaluation import evaluate_run, load_ground_truth
from src.extraction import AnthropicExtractor
from src.pipeline import run_pipeline_from_excel
from src.schemas import RunResult


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evalúa el pipeline MTO Intelligence contra un ground truth manual."
    )
    parser.add_argument("--input", type=Path, help="Ruta al archivo XLSX MTO a procesar.")
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="Ruta a un automatic_snapshot.json ya ejecutado (evita volver a llamar al LLM).",
    )
    parser.add_argument(
        "--ground-truth",
        type=Path,
        required=True,
        help="Ruta al JSON de referencia manual.",
    )
    parser.add_argument("--model", type=str, default=None, help="Modelo Anthropic (override .env).")
    parser.add_argument("--concurrency", type=int, default=5, help="Concurrencia máxima.")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Ruta opcional donde guardar el informe de evaluación JSON.",
    )
    args = parser.parse_args(argv)

    if not args.input and not args.snapshot:
        parser.error("Debes especificar --input <xlsx> o --snapshot <automatic_snapshot.json>.")

    gt = load_ground_truth(args.ground_truth)

    if args.snapshot:
        run_res = RunResult.model_validate_json(args.snapshot.read_text(encoding="utf-8"))
    else:
        model_id = args.model or get_llm_model()
        extractor = AnthropicExtractor(model_id=model_id)

        def _cb(done: int, total: int, row, res) -> None:
            status = "ERROR" if res.failed else f"{len(res.components)} comp"
            print(f"  [{done}/{total}] Fila {row.row_number} (ITEM {row.item}): {status}")

        print(f"Ejecutando pipeline real con modelo={model_id} sobre {args.input} ...")
        _, run_res = run_pipeline_from_excel(
            args.input,
            extractor=extractor,
            concurrency=args.concurrency,
            progress_callback=_cb,
        )

    report = evaluate_run(run_res, gt, require_automatic_snapshot=True)

    print("\n=== INFORME DE EVALUACIÓN ===")
    print(f"Dataset GT       : {report.dataset_name} ({report.ground_truth_review_status})")
    print(f"Modelo           : {run_res.model_id} ({run_res.provider})")
    print(f"Política         : run={report.policy_version_run} | gt={report.policy_version_gt} | coincide={report.policy_version_match}")
    print(f"Snapshot auto    : {report.evaluated_on_automatic_snapshot}")
    print(f"Filas evaluadas  : {report.total_rows_evaluated} (fallidas API: {report.failed_rows})")
    print(
        f"Componentes      : esperados={report.total_expected_components} | "
        f"predichos={report.total_predicted_components} | alineados={report.aligned_pairs} | "
        f"omitidos={report.omitted_components} | extras={report.extra_components}"
    )
    print("\n--- Métricas principales ---")
    print(f"Automatización correcta de filas (KPI): {report.row_correct_automation.display}")
    print(f"Precisión de aprobación automática    : {report.approval_precision.display}")
    print(f"Tasa de error crítico                 : {report.critical_error_rate.display}")
    print(f"Cobertura automática por componente   : {report.component_correct_coverage.display}")
    print(f"Revisión manual innecesaria           : {report.unnecessary_manual_review.display}")
    print(f"Revisiones por fallo de extracción    : {report.extraction_failure_reviews}")
    print(f"Fallos de completitud (omisiones)     : {report.completeness_omission_rate.display}")
    print(f"Cobertura de alineación               : {report.alignment_coverage.display}")
    print(f"Cantidades correctas                  : {report.quantity_accuracy.display}")

    print("\n--- Exactitud por atributo (sobre pares alineados) ---")
    for attr, m in report.attribute_accuracy.items():
        excl = f" [excluidos={m.excluded_count}]" if m.excluded_count else ""
        print(f"  {attr:<10}: {m.display}{excl}")

    print("\n--- Coste y latencia ---")
    if report.cost_per_row_eur is not None:
        print(f"Coste total estimado  : {report.total_cost_eur:.6f} EUR")
        print(f"Coste por fila        : {report.cost_per_row_eur:.6f} EUR")
    else:
        print(f"Coste                 : {report.cost_note}")
    print(
        f"Latencia total        : {report.wall_seconds:.2f} s "
        f"({report.rows_per_minute or 'N/A'} filas/min)"
    )

    if report.deviations_from_pilot:
        print("\n--- Desviaciones respecto a hipótesis de piloto ---")
        for dev in report.deviations_from_pilot:
            print(f"  - {dev}")

    if report.mismatches:
        print(f"\n--- Discrepancias registradas ({len(report.mismatches)}) ---")
        for mm in report.mismatches[:25]:
            print(
                f"  Fila {mm.row_number} (ITEM {mm.item}) [{mm.kind}] "
                f"gt={mm.gt_component_id} pred={mm.pred_component_id}: {mm.detail}"
            )
        if len(report.mismatches) > 25:
            print(f"  ... y {len(report.mismatches) - 25} más (ver JSON de salida).")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        print(f"\nInforme guardado en: {args.output}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
