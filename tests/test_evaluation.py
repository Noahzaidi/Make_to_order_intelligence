"""Unit tests for the independent 1:1 ground-truth evaluator."""

from __future__ import annotations

import pytest

from src.evaluation import (
    GroundTruthComponent,
    GroundTruthDataset,
    GroundTruthRow,
    evaluate_run,
)
from src.schemas import (
    ComponentStatus,
    NormalizedComponent,
    RunResult,
    RunTimings,
)


def _make_pred(
    row_number: int,
    comp_id: str,
    nombre: str,
    *,
    role: str = "primary",
    material: str | None = "AC",
    calidad: str | None = "8.8",
    grupo_calidad: str | None = "G5",
    medida: str | None = "M12",
    longitud: str | None = "50",
    unidad_longitud: str | None = "mm",
    norma: str | None = "ISO 4017",
    acabado: str | None = "",
    cantidad_final: float | None = 100.0,
    status: ComponentStatus = ComponentStatus.RESUELTA,
    resolution_origin: str = "automatic",
) -> NormalizedComponent:
    return NormalizedComponent(
        source_id=f"R{row_number}",
        component_id=comp_id,
        row_index=row_number - 1,
        component_index=0,
        sheet="MTO",
        row_number=row_number,
        item=str(row_number),
        role=role,  # type: ignore[arg-type]
        component_span=nombre,
        nombre=nombre,
        material=material,
        calidad=calidad,
        grupo_calidad=grupo_calidad,
        medida=medida,
        longitud=longitud,
        unidad_longitud=unidad_longitud,
        norma=norma,
        acabado=acabado,
        cantidad_original=100.0,
        multiplicador=1.0,
        cantidad_final=cantidad_final,
        unidad="uds",
        status=status,
        resolution_origin=resolution_origin,  # type: ignore[arg-type]
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
    )


def _make_run(components: list[NormalizedComponent]) -> RunResult:
    return RunResult(
        run_id="test_run",
        input_file="test.xlsx",
        model_id="fake",
        provider="fake",
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
        components=components,
        timings=RunTimings(
            started_at_utc="2026-12-09T00:00:00Z",
            finished_at_utc="2026-12-09T00:00:01Z",
            total_wall_seconds=1.0,
            rows_per_minute=120.0,
        ),
        rows_attempted=2,
        rows_succeeded=2,
    )


def test_extra_omitted_grade_error_penalized_and_order_independent() -> None:
    gt = GroundTruthDataset(
        dataset_name="evaluator_regression",
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
        rows=[
            GroundTruthRow(
                row_number=5,
                item="1",
                expected_components=[
                    GroundTruthComponent(
                        gt_component_id="G1",
                        role="primary",
                        nombre="TORNILLO",
                        material="AC",
                        calidad="8.8",
                        grupo_calidad="G5",
                        medida="M12",
                        longitud="50",
                        unidad_longitud="mm",
                        norma="ISO 4017",
                        acabado="",
                        cantidad_final=100.0,
                        expected_status=ComponentStatus.RESUELTA,
                    ),
                    GroundTruthComponent(
                        gt_component_id="G2",
                        role="secondary",
                        nombre="TUERCA",
                        material="AC",
                        calidad="8",
                        grupo_calidad="G8",
                        medida="M12",
                        longitud="N/A",
                        norma="ISO 4032",
                        acabado="",
                        cantidad_final=100.0,
                        expected_status=ComponentStatus.RESUELTA,
                    ),
                ],
            ),
            GroundTruthRow(
                row_number=6,
                item="2",
                expected_components=[
                    GroundTruthComponent(
                        gt_component_id="G3",
                        role="primary",
                        nombre="TORNILLO",
                        material="INOX",
                        calidad="A4-70",
                        grupo_calidad="G3",
                        medida="M10",
                        longitud="40",
                        unidad_longitud="mm",
                        norma="ISO 4014",
                        acabado="",
                        cantidad_final=50.0,
                        expected_status=ComponentStatus.RESUELTA,
                    )
                ],
            ),
        ],
    )

    # Fila 5: orden invertido, G2 (TUERCA) OMITIDA, EXTRA ARANDELA aprobada por error, G1 con grado erróneo (G6 en vez de G5)
    # Fila 6: correcta (equivalencia de grupo G3: '316' == 'A4-70')
    preds = [
        _make_pred(
            5,
            "P_EXTRA",
            "ARANDELA",
            role="secondary",
            longitud="N/A",
            unidad_longitud=None,
            status=ComponentStatus.RESUELTA,
        ),
        _make_pred(
            5,
            "P1",
            "TORNILLO",
            calidad="10.9",
            grupo_calidad="G6",  # error de grado aprobado automáticamente!
            status=ComponentStatus.RESUELTA,
        ),
        _make_pred(
            6,
            "P3",
            "TORNILLO",
            material="INOX",
            calidad="316",
            grupo_calidad="G3",  # equivalente a A4-70
            medida="M10",
            longitud="40",
            unidad_longitud="mm",
            norma="ISO 4014",
            cantidad_final=50.0,
            status=ComponentStatus.RESUELTA,
        ),
    ]
    report = evaluate_run(_make_run(preds), gt)
    assert report.omitted_components == 1
    assert report.extra_components == 1
    assert report.aligned_pairs == 2
    assert report.row_correct_automation.numerator == 1
    assert report.row_correct_automation.denominator == 2
    # 3 aprobados automáticamente: solo P3 es correcto; P1 (grado mal) y P_EXTRA son errores críticos!
    assert report.approval_precision.numerator == 1
    assert report.approval_precision.denominator == 3
    assert report.critical_error_rate.numerator == 2
    assert report.critical_error_rate.denominator == 3
    # Cobertura por componente: 1 / 3 esperados
    assert report.component_correct_coverage.numerator == 1
    assert report.component_correct_coverage.denominator == 3
    # Exactitud de calidad sobre pares alineados: 1/2 (P3 acierta por equivalencia G3, P1 falla)
    assert report.attribute_accuracy["calidad"].numerator == 1
    assert report.attribute_accuracy["calidad"].denominator == 2


def test_zero_approvals_returns_na_never_100_percent() -> None:
    gt = GroundTruthDataset(
        dataset_name="zero_approvals",
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
        rows=[
            GroundTruthRow(
                row_number=5,
                item="1",
                expected_components=[
                    GroundTruthComponent(
                        gt_component_id="G1",
                        nombre="TORNILLO",
                        material=None,
                        calidad="8.8",
                        grupo_calidad="G5",
                        medida="M10",
                        longitud="40",
                        unidad_longitud="mm",
                        norma="ISO 4017",
                        acabado="CINCADO",
                        cantidad_final=100.0,
                        expected_status=ComponentStatus.REVISION_MANUAL,
                    )
                ],
            )
        ],
    )
    preds = [
        _make_pred(
            5,
            "P1",
            "TORNILLO",
            material=None,
            calidad="8.8",
            grupo_calidad="G5",
            medida="M10",
            longitud="40",
            norma="ISO 4017",
            acabado="CINCADO",
            status=ComponentStatus.REVISION_MANUAL,
        )
    ]
    report = evaluate_run(_make_run(preds), gt)
    assert report.total_auto_approved == 0
    assert report.approval_precision.display == "N/A"
    assert report.approval_precision.rate is None
    assert report.critical_error_rate.display == "N/A"
    assert report.unnecessary_manual_review.display == "N/A"


def test_evaluation_refuses_human_edited_run_without_snapshot() -> None:
    gt = GroundTruthDataset(
        dataset_name="snap_guard",
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
        rows=[],
    )
    edited_pred = _make_pred(5, "P1", "TORNILLO", resolution_origin="human_edit")
    with pytest.raises(ValueError):
        evaluate_run(_make_run([edited_pred]), gt, require_automatic_snapshot=True)


def test_multi_sheet_same_row_number_not_double_counted_and_unmatched_sheet_penalized() -> None:
    gt = GroundTruthDataset(
        dataset_name="multi_sheet_regression",
        policy_version="0.1.0-provisional",
        rules_version="1.0.0",
        rows=[
            GroundTruthRow(
                sheet="SheetA",
                row_number=5,
                item="A-1",
                expected_components=[
                    GroundTruthComponent(
                        gt_component_id="GA1",
                        nombre="TORNILLO",
                        material="AC",
                        calidad="8.8",
                        grupo_calidad="G5",
                        medida="M12",
                        longitud="50",
                        unidad_longitud="mm",
                        norma="ISO 4017",
                        acabado="",
                        cantidad_final=100.0,
                        expected_status=ComponentStatus.RESUELTA,
                    )
                ],
            ),
            GroundTruthRow(
                sheet="SheetB",
                row_number=5,
                item="B-1",
                expected_components=[
                    GroundTruthComponent(
                        gt_component_id="GB1",
                        nombre="TORNILLO",
                        material="AC",
                        calidad="8.8",
                        grupo_calidad="G5",
                        medida="M12",
                        longitud="50",
                        unidad_longitud="mm",
                        norma="ISO 4017",
                        acabado="",
                        cantidad_final=100.0,
                        expected_status=ComponentStatus.RESUELTA,
                    )
                ],
            ),
        ],
    )
    pred_a = _make_pred(5, "PA1", "TORNILLO")
    pred_a.sheet = "SheetA"
    # Extra auto-approved prediction on an unmatched sheet sharing the same row_number=5
    pred_c = _make_pred(5, "PC_EXTRA", "TORNILLO")
    pred_c.sheet = "SheetC"

    report = evaluate_run(_make_run([pred_a, pred_c]), gt)
    # SheetA!5 matches; SheetB!5 is omitted (NOT double-matched against SheetA!5)
    assert report.row_correct_automation.numerator == 1
    assert report.row_correct_automation.denominator == 2
    assert report.omitted_components == 1
    # SheetC!5 is accounted as an extra component AND a critical false approval
    assert report.extra_components == 1
    assert report.approval_precision.numerator == 1
    assert report.approval_precision.denominator == 2
    assert report.critical_error_rate.numerator == 1
    assert report.critical_error_rate.denominator == 2
