"""Evaluador independiente contra ground truth manual.

Características clave:
- Alinea componentes 1:1 dentro de la misma fila de origen sin depender del orden.
- Evita dobles conteos y registra omisiones, extras, asignaciones incorrectas
  y errores de multiplicidad/cantidad.
- Evalúa SIEMPRE el snapshot automático previo a ediciones humanas.
- Reporta numeradores, denominadores y conteos absolutos. Denominador 0 => 'N/A'.
- No oculta omisiones ni casos excluidos por incertidumbre en referencia.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field

from src.evidence import strip_accents_upper
from src.schemas import (
    ATTRIBUTE_NAMES,
    ComponentStatus,
    NormalizedComponent,
    RunResult,
)


class GroundTruthComponent(BaseModel):
    """Un componente esperado dentro de una fila del ground truth manual."""

    gt_component_id: str
    role: Literal["primary", "secondary"] = "primary"
    evidence_keywords: list[str] = Field(default_factory=list)
    nombre: Optional[str] = None
    material: Optional[str] = None
    calidad: Optional[str] = None
    grupo_calidad: Optional[str] = None
    medida: Optional[str] = None
    longitud: Optional[str] = None
    unidad_longitud: Optional[str] = None
    norma: Optional[str] = None
    acabado: Optional[str] = None
    multiplicador: Optional[float] = None
    cantidad_final: Optional[float] = None
    expected_status: ComponentStatus
    certainty: Literal["inequivoco", "ambiguo"] = "inequivoco"
    source_basis: Literal["regla_oficial", "politica_provisional", "mixta"] = "mixta"
    justification: str = ""
    # Atributos cuya verdad de referencia es incierta bajo política actual (p. ej. 8.8 global en set)
    uncertain_attributes: list[str] = Field(default_factory=list)


class GroundTruthRow(BaseModel):
    """Una fila de entrada de referencia con sus 1..N componentes esperados."""

    row_number: int
    item: Optional[str] = None
    sheet: str = "MTO"
    expected_components: list[GroundTruthComponent] = Field(default_factory=list)
    notes: str = ""


class GroundTruthDataset(BaseModel):
    """Dataset manual de referencia independiente del pipeline."""

    dataset_name: str
    policy_version: str
    rules_version: str
    review_status: str = "pendiente_revision_humana"
    description: str = ""
    rows: list[GroundTruthRow] = Field(default_factory=list)


class MetricValue(BaseModel):
    """Métrica transparente con numerador, denominador y representación N/A si den==0."""

    numerator: int
    denominator: int
    rate: Optional[float] = None
    display: str = "N/A"
    excluded_count: int = 0
    excluded_reason: Optional[str] = None

    @classmethod
    def from_counts(
        cls,
        numerator: int,
        denominator: int,
        *,
        excluded_count: int = 0,
        excluded_reason: Optional[str] = None,
    ) -> "MetricValue":
        if denominator <= 0:
            return cls(
                numerator=numerator,
                denominator=0,
                rate=None,
                display="N/A",
                excluded_count=excluded_count,
                excluded_reason=excluded_reason,
            )
        rate = numerator / denominator
        return cls(
            numerator=numerator,
            denominator=denominator,
            rate=round(rate, 6),
            display=f"{rate * 100:.2f}% ({numerator}/{denominator})",
            excluded_count=excluded_count,
            excluded_reason=excluded_reason,
        )


class PairMismatch(BaseModel):
    row_number: int
    item: Optional[str]
    gt_component_id: Optional[str]
    pred_component_id: Optional[str]
    kind: Literal[
        "omitted",
        "extra",
        "wrong_attribute",
        "wrong_quantity",
        "critical_false_approval",
        "unnecessary_review",
    ]
    detail: str


class EvaluationReport(BaseModel):
    """Informe completo de evaluación de automatización, seguridad, atributos y coste."""

    dataset_name: str
    ground_truth_review_status: str
    policy_version_gt: str
    policy_version_run: str
    policy_version_match: bool
    evaluated_on_automatic_snapshot: bool

    # Conteos absolutos
    total_rows_evaluated: int
    total_expected_components: int
    total_predicted_components: int
    aligned_pairs: int
    omitted_components: int
    extra_components: int
    failed_rows: int
    total_auto_approved: int
    total_expected_resolvable: int

    # Métricas principales y de diagnóstico
    row_correct_automation: MetricValue  # KPI principal
    approval_precision: MetricValue
    critical_error_rate: MetricValue
    component_correct_coverage: MetricValue
    unnecessary_manual_review: MetricValue
    extraction_failure_reviews: int
    completeness_omission_rate: MetricValue
    quantity_accuracy: MetricValue
    attribute_accuracy: dict[str, MetricValue]
    alignment_coverage: MetricValue

    # Coste y latencia del run evaluado
    cost_per_row_eur: Optional[float] = None
    total_cost_eur: Optional[float] = None
    cost_note: str = "NO_MEDIDO"
    wall_seconds: Optional[float] = None
    rows_per_minute: Optional[float] = None

    # Objetivos de referencia para piloto (hipótesis iniciales, NO compromisos)
    pilot_targets: dict[str, Any] = Field(
        default_factory=lambda: {
            "row_correct_automation_target": 0.70,
            "approval_precision_target": 0.995,
            "critical_error_rate_max": 0.005,
            "note": "Objetivos de referencia para piloto; pendientes de calibración con Compras.",
        }
    )
    deviations_from_pilot: list[str] = Field(default_factory=list)
    mismatches: list[PairMismatch] = Field(default_factory=list)


def load_ground_truth(path: Union[str, Path]) -> GroundTruthDataset:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return GroundTruthDataset.model_validate(data)


def _norm_str(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    return re.sub(r"\s+", " ", strip_accents_upper(val)).strip()


def _attributes_match(
    attr: str,
    gt: GroundTruthComponent,
    pred: NormalizedComponent,
) -> bool:
    """Compara un atributo normalizado conforme a las reglas oficiales."""
    if attr == "calidad":
        # Dos valores del mismo grupo G1-G14 son equivalentes (§5)
        if gt.grupo_calidad is not None or pred.grupo_calidad is not None:
            return gt.grupo_calidad == pred.grupo_calidad
        return _norm_str(gt.calidad) == _norm_str(pred.calidad)

    if attr == "longitud":
        gt_l = _norm_str(gt.longitud)
        pr_l = _norm_str(pred.longitud)
        if gt_l == "N/A" and pr_l == "N/A":
            return True
        if gt_l != pr_l:
            return False
        return _norm_str(gt.unidad_longitud) == _norm_str(pred.unidad_longitud)

    if attr == "acabado":
        # Distinguir vacío válido ("") de ausente/ambiguo (None)
        if gt.acabado is None or pred.acabado is None:
            return gt.acabado is None and pred.acabado is None
        return _norm_str(gt.acabado) == _norm_str(pred.acabado)

    return _norm_str(getattr(gt, attr)) == _norm_str(getattr(pred, attr))


def _quantities_match(gt: GroundTruthComponent, pred: NormalizedComponent) -> bool:
    if gt.cantidad_final is None or pred.cantidad_final is None:
        return gt.cantidad_final is None and pred.cantidad_final is None
    return abs(gt.cantidad_final - pred.cantidad_final) <= 1e-6


def _pair_score(gt: GroundTruthComponent, pred: NormalizedComponent) -> float:
    """Puntuación determinista de similitud para alineación 1:1 dentro de una misma fila."""
    score = 0.0
    # 1. Tipo normalizado (criterio principal de identidad)
    if _norm_str(gt.nombre) == _norm_str(pred.nombre) and gt.nombre is not None:
        score += 100.0
    else:
        # Penalizar fuerte cruce de tipos distintos, pero permitir detectar asignación errónea si no hay mejor par
        score -= 50.0

    # 2. Rol dentro del set
    if gt.role == pred.role:
        score += 15.0

    # 3. Solapamiento de palabras clave de evidencia en component_span
    span_u = strip_accents_upper(pred.component_span or "")
    for kw in gt.evidence_keywords:
        if kw and strip_accents_upper(kw) in span_u:
            score += 12.0

    # 4. Coincidencia en norma / calidad / medida para desempatar componentes del mismo tipo
    if gt.norma and pred.norma and _norm_str(gt.norma) == _norm_str(pred.norma):
        score += 10.0
    if gt.calidad and pred.calidad and _attributes_match("calidad", gt, pred):
        score += 10.0
    if gt.medida and pred.medida and _norm_str(gt.medida) == _norm_str(pred.medida):
        score += 5.0
    if gt.cantidad_final is not None and pred.cantidad_final is not None and _quantities_match(gt, pred):
        score += 5.0

    return score


def align_row_components(
    gt_components: list[GroundTruthComponent],
    pred_components: list[NormalizedComponent],
) -> tuple[
    list[tuple[GroundTruthComponent, NormalizedComponent]],
    list[GroundTruthComponent],
    list[NormalizedComponent],
]:
    """Alineación óptima 1:1 dentro de una fila sin depender del orden y sin dobles conteos.

    Solo empareja si comparten identidad/tipo o puntuación positiva (> 0) para no
    enmascarar una omisión + un extra de distinto tipo como un 'emparejamiento'.
    """
    n_gt = len(gt_components)
    n_pr = len(pred_components)
    if n_gt == 0 or n_pr == 0:
        return [], list(gt_components), list(pred_components)

    # Construcción de matriz de puntuaciones y emparejamiento exacto (filas tienen pocos componentes;
    # búsqueda exacta si <= 8, greedy por mejor score si > 8)
    scores = [
        [_pair_score(gt, pr) for pr in pred_components] for gt in gt_components
    ]

    best_pairs: list[tuple[int, int]] = []
    if n_gt <= 8 and n_pr <= 8:
        best_total = -1e18

        def _backtrack(gt_idx: int, used_pr: int, current_score: float, acc: list[tuple[int, int]]) -> None:
            nonlocal best_total, best_pairs
            if gt_idx == n_gt:
                if current_score > best_total:
                    best_total = current_score
                    best_pairs = list(acc)
                return
            # Opción 1: dejar gt_idx sin emparejar (omisión)
            _backtrack(gt_idx + 1, used_pr, current_score, acc)
            # Opción 2: emparejar con pr_idx libre si score > 0
            for pr_idx in range(n_pr):
                if not (used_pr & (1 << pr_idx)) and scores[gt_idx][pr_idx] > 0:
                    acc.append((gt_idx, pr_idx))
                    _backtrack(gt_idx + 1, used_pr | (1 << pr_idx), current_score + scores[gt_idx][pr_idx], acc)
                    acc.pop()

        _backtrack(0, 0, 0.0, [])
    else:
        candidates = [
            (scores[i][j], i, j)
            for i in range(n_gt)
            for j in range(n_pr)
            if scores[i][j] > 0
        ]
        candidates.sort(key=lambda x: x[0], reverse=True)
        used_g: set[int] = set()
        used_p: set[int] = set()
        for _, i, j in candidates:
            if i not in used_g and j not in used_p:
                best_pairs.append((i, j))
                used_g.add(i)
                used_p.add(j)

    matched_g = {i for i, _ in best_pairs}
    matched_p = {j for _, j in best_pairs}
    pairs = [(gt_components[i], pred_components[j]) for i, j in sorted(best_pairs)]
    omitted = [gt_components[i] for i in range(n_gt) if i not in matched_g]
    extras = [pred_components[j] for j in range(n_pr) if j not in matched_p]
    return pairs, omitted, extras


def _is_component_values_correct(gt: GroundTruthComponent, pred: NormalizedComponent) -> tuple[bool, list[str]]:
    """Comprueba si todos los atributos evaluables y la cantidad coinciden exactamente."""
    diffs: list[str] = []
    for attr in ATTRIBUTE_NAMES:
        if attr in gt.uncertain_attributes:
            continue
        if not _attributes_match(attr, gt, pred):
            diffs.append(
                f"{attr}: esperado={getattr(gt, attr)!r}, obtenido={getattr(pred, attr)!r}"
            )
    if gt.cantidad_final is not None and not _quantities_match(gt, pred):
        diffs.append(
            f"cantidad_final: esperado={gt.cantidad_final!r}, obtenido={pred.cantidad_final!r}"
        )
    return len(diffs) == 0, diffs


def evaluate_run(
    run_result: RunResult,
    ground_truth: GroundTruthDataset,
    *,
    require_automatic_snapshot: bool = True,
) -> EvaluationReport:
    """Evalúa un RunResult (o su snapshot automático) contra el ground truth manual."""
    # Verificar que no se evalúan ediciones humanas
    has_human_edits = any(
        comp.resolution_origin != "automatic" or len(comp.human_edits) > 0
        for comp in run_result.components
    )
    evaluated_on_auto = not has_human_edits
    if require_automatic_snapshot and has_human_edits:
        # Si existe snapshot automático guardado en disco, cargarlo automáticamente
        if run_result.automatic_snapshot_path and Path(run_result.automatic_snapshot_path).exists():
            snap_data = json.loads(
                Path(run_result.automatic_snapshot_path).read_text(encoding="utf-8")
            )
            run_result = RunResult.model_validate(snap_data)
            evaluated_on_auto = True
        else:
            raise ValueError(
                "El RunResult contiene ediciones humanas y no dispone de snapshot automático "
                "en disco; la evaluación exige medir el snapshot previo a revisión humana."
            )

    # Indexar componentes predichos por (sheet, row_number) para evitar colisiones entre hojas
    # y usar pop() al consumirlos para impedir dobles conteos.
    preds_by_row: dict[tuple[str, int], list[NormalizedComponent]] = {}
    for comp in run_result.components:
        key = (comp.sheet, comp.row_number)
        preds_by_row.setdefault(key, []).append(comp)

    failed_row_keys = {
        (inc.sheet, inc.row_number)
        for inc in run_result.row_incidents
        if inc.code.value == "EXTRACTION_FAILED"
    }

    total_rows = len(ground_truth.rows)
    rows_correctly_automated = 0

    total_expected = 0
    total_predicted = 0
    total_aligned = 0
    total_omitted = 0
    total_extras = 0

    total_auto_approved = 0
    correct_auto_approved = 0
    incorrect_auto_approved = 0

    total_expected_resolvable = 0
    unnecessary_review_count = 0
    extraction_failure_review_count = 0

    qty_correct = 0
    qty_determinable = 0

    attr_correct: dict[str, int] = {a: 0 for a in ATTRIBUTE_NAMES}
    attr_evaluable: dict[str, int] = {a: 0 for a in ATTRIBUTE_NAMES}
    attr_excluded: dict[str, int] = {a: 0 for a in ATTRIBUTE_NAMES}

    mismatches: list[PairMismatch] = []

    for gt_row in ground_truth.rows:
        row_key = (gt_row.sheet, gt_row.row_number)
        pred_list = preds_by_row.pop(row_key, [])
        total_expected += len(gt_row.expected_components)
        total_predicted += len(pred_list)

        pairs, omitted, extras = align_row_components(gt_row.expected_components, pred_list)
        total_aligned += len(pairs)
        total_omitted += len(omitted)
        total_extras += len(extras)

        for om in omitted:
            if om.expected_status == ComponentStatus.RESUELTA:
                total_expected_resolvable += 1
            if om.cantidad_final is not None:
                qty_determinable += 1
            mismatches.append(
                PairMismatch(
                    row_number=gt_row.row_number,
                    item=gt_row.item,
                    gt_component_id=om.gt_component_id,
                    pred_component_id=None,
                    kind="omitted",
                    detail=f"Componente esperado omitido ({gt_row.sheet}!{gt_row.row_number}): {om.nombre} ({om.gt_component_id})",
                )
            )

        for ex in extras:
            if ex.status == ComponentStatus.RESUELTA:
                total_auto_approved += 1
                incorrect_auto_approved += 1
                mismatches.append(
                    PairMismatch(
                        row_number=gt_row.row_number,
                        item=gt_row.item,
                        gt_component_id=None,
                        pred_component_id=ex.component_id,
                        kind="critical_false_approval",
                        detail=f"Componente EXTRA aprobado automáticamente ({gt_row.sheet}!{gt_row.row_number}): {ex.nombre} ({ex.component_id})",
                    )
                )
            else:
                mismatches.append(
                    PairMismatch(
                        row_number=gt_row.row_number,
                        item=gt_row.item,
                        gt_component_id=None,
                        pred_component_id=ex.component_id,
                        kind="extra",
                        detail=f"Componente EXTRA en revisión ({gt_row.sheet}!{gt_row.row_number}): {ex.nombre} ({ex.component_id})",
                    )
                )

        row_all_ok_auto = (
            len(omitted) == 0
            and len(extras) == 0
            and len(gt_row.expected_components) > 0
            and row_key not in failed_row_keys
        )

        for gt_c, pr_c in pairs:
            if gt_c.expected_status == ComponentStatus.RESUELTA:
                total_expected_resolvable += 1

            # Evaluación por atributo
            for attr in ATTRIBUTE_NAMES:
                if attr in gt_c.uncertain_attributes:
                    attr_excluded[attr] += 1
                    continue
                attr_evaluable[attr] += 1
                if _attributes_match(attr, gt_c, pr_c):
                    attr_correct[attr] += 1
                else:
                    mismatches.append(
                        PairMismatch(
                            row_number=gt_row.row_number,
                            item=gt_row.item,
                            gt_component_id=gt_c.gt_component_id,
                            pred_component_id=pr_c.component_id,
                            kind="wrong_attribute",
                            detail=(
                                f"{attr}: esperado={getattr(gt_c, attr)!r} "
                                f"(grp={gt_c.grupo_calidad}), obtenido={getattr(pr_c, attr)!r} "
                                f"(grp={pr_c.grupo_calidad})"
                            ),
                        )
                    )

            # Cantidad
            if gt_c.cantidad_final is not None:
                qty_determinable += 1
                if _quantities_match(gt_c, pr_c):
                    qty_correct += 1
                else:
                    mismatches.append(
                        PairMismatch(
                            row_number=gt_row.row_number,
                            item=gt_row.item,
                            gt_component_id=gt_c.gt_component_id,
                            pred_component_id=pr_c.component_id,
                            kind="wrong_quantity",
                            detail=f"esperado={gt_c.cantidad_final}, obtenido={pr_c.cantidad_final}",
                        )
                    )

            vals_ok, diffs = _is_component_values_correct(gt_c, pr_c)

            if pr_c.status == ComponentStatus.RESUELTA:
                total_auto_approved += 1
                # Aprobación correcta exige: componente resoluble en GT, sin incertidumbre bloqueante, valores/cantidad correctos
                if gt_c.expected_status == ComponentStatus.RESUELTA and vals_ok:
                    correct_auto_approved += 1
                else:
                    incorrect_auto_approved += 1
                    row_all_ok_auto = False
                    mismatches.append(
                        PairMismatch(
                            row_number=gt_row.row_number,
                            item=gt_row.item,
                            gt_component_id=gt_c.gt_component_id,
                            pred_component_id=pr_c.component_id,
                            kind="critical_false_approval",
                            detail=(
                                f"Aprobación errónea (esperado={gt_c.expected_status.value}): "
                                + ("; ".join(diffs) if diffs else "bloqueado por regla/política")
                            ),
                        )
                    )
            else:
                row_all_ok_auto = False
                if gt_c.expected_status == ComponentStatus.RESUELTA:
                    if vals_ok:
                        unnecessary_review_count += 1
                        mismatches.append(
                            PairMismatch(
                                row_number=gt_row.row_number,
                                item=gt_row.item,
                                gt_component_id=gt_c.gt_component_id,
                                pred_component_id=pr_c.component_id,
                                kind="unnecessary_review",
                                detail="Resoluble con valores correctos enviado innecesariamente a revisión.",
                            )
                        )
                    else:
                        extraction_failure_review_count += 1

        if row_all_ok_auto:
            rows_correctly_automated += 1

    # Contabilizar cualquier predicción residual en hojas/filas que no existan en el ground truth
    for (u_sheet, u_row_num), unmatched_list in sorted(preds_by_row.items()):
        total_predicted += len(unmatched_list)
        total_extras += len(unmatched_list)
        for ex in unmatched_list:
            if ex.status == ComponentStatus.RESUELTA:
                total_auto_approved += 1
                incorrect_auto_approved += 1
                mismatches.append(
                    PairMismatch(
                        row_number=u_row_num,
                        item=ex.item,
                        gt_component_id=None,
                        pred_component_id=ex.component_id,
                        kind="critical_false_approval",
                        detail=(
                            f"Componente EXTRA en fila no presente en ground truth "
                            f"({u_sheet}!{u_row_num}) aprobado automáticamente: "
                            f"{ex.nombre} ({ex.component_id})"
                        ),
                    )
                )
            else:
                mismatches.append(
                    PairMismatch(
                        row_number=u_row_num,
                        item=ex.item,
                        gt_component_id=None,
                        pred_component_id=ex.component_id,
                        kind="extra",
                        detail=(
                            f"Componente EXTRA en fila no presente en ground truth "
                            f"({u_sheet}!{u_row_num}): {ex.nombre} ({ex.component_id})"
                        ),
                    )
                )

    # Construcción de métricas finales
    row_auto_metric = MetricValue.from_counts(rows_correctly_automated, total_rows)
    approval_prec = MetricValue.from_counts(correct_auto_approved, total_auto_approved)
    critical_err = MetricValue.from_counts(incorrect_auto_approved, total_auto_approved)
    comp_cov = MetricValue.from_counts(correct_auto_approved, total_expected)
    unnec_rev = MetricValue.from_counts(unnecessary_review_count, total_expected_resolvable)
    omission_rate = MetricValue.from_counts(total_omitted, total_expected)
    qty_acc = MetricValue.from_counts(qty_correct, qty_determinable)
    align_cov = MetricValue.from_counts(total_aligned, total_expected)

    attr_metrics: dict[str, MetricValue] = {}
    for attr in ATTRIBUTE_NAMES:
        attr_metrics[attr] = MetricValue.from_counts(
            attr_correct[attr],
            attr_evaluable[attr],
            excluded_count=attr_excluded[attr],
            excluded_reason=(
                "Excluidos por incertidumbre/alcance ambiguo en ground truth"
                if attr_excluded[attr] > 0
                else None
            ),
        )

    deviations: list[str] = []
    if row_auto_metric.rate is None:
        deviations.append("Automatización correcta de filas: N/A (sin filas evaluadas).")
    elif row_auto_metric.rate < 0.70:
        deviations.append(
            f"Automatización correcta de filas ({row_auto_metric.display}) por debajo "
            "de la hipótesis de piloto (>=70,0%)."
        )
    if approval_prec.rate is None:
        deviations.append(
            "Precisión de aprobación automática: N/A (0 aprobaciones automáticas; "
            "no se puede inferir cumplimiento de >=99,5%)."
        )
    elif approval_prec.rate < 0.995:
        deviations.append(
            f"Precisión de aprobación automática ({approval_prec.display}) por debajo "
            "de la hipótesis de seguridad (>=99,5%)."
        )

    return EvaluationReport(
        dataset_name=ground_truth.dataset_name,
        ground_truth_review_status=ground_truth.review_status,
        policy_version_gt=ground_truth.policy_version,
        policy_version_run=run_result.policy_version,
        policy_version_match=(ground_truth.policy_version == run_result.policy_version),
        evaluated_on_automatic_snapshot=evaluated_on_auto,
        total_rows_evaluated=total_rows,
        total_expected_components=total_expected,
        total_predicted_components=total_predicted,
        aligned_pairs=total_aligned,
        omitted_components=total_omitted,
        extra_components=total_extras,
        failed_rows=len(failed_row_keys),
        total_auto_approved=total_auto_approved,
        total_expected_resolvable=total_expected_resolvable,
        row_correct_automation=row_auto_metric,
        approval_precision=approval_prec,
        critical_error_rate=critical_err,
        component_correct_coverage=comp_cov,
        unnecessary_manual_review=unnec_rev,
        extraction_failure_reviews=extraction_failure_review_count,
        completeness_omission_rate=omission_rate,
        quantity_accuracy=qty_acc,
        attribute_accuracy=attr_metrics,
        alignment_coverage=align_cov,
        cost_per_row_eur=run_result.cost.cost_per_row_eur,
        total_cost_eur=run_result.cost.estimated_cost_eur,
        cost_note=run_result.cost.note,
        wall_seconds=run_result.timings.total_wall_seconds,
        rows_per_minute=run_result.timings.rows_per_minute,
        deviations_from_pilot=deviations,
        mismatches=mismatches,
    )
