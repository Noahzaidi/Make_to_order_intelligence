"""Pipeline integration tests (with FakeExtractor), human edit revalidation,
API failure resilience, flexible workbook formats, and safe XLSX export.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl

from src.config_loader import load_policy, load_rules
from src.export import export_run_to_bytes, sanitize_excel_value
from src.extraction import FakeExtractor
from src.pipeline import append_human_edit_audit, run_pipeline_from_excel
from src.schemas import (
    ComponentStatus,
    LLMEvidenceItem,
    LLMRawAttributes,
    LLMRawComponent,
    LLMRowExtraction,
    ReviewReasonCode,
    RunResult,
    SourceRow,
)
from src.validation import apply_human_edit_and_revalidate

RULES = load_rules()
POLICY = load_policy()


def _make_xlsx(rows: list[list[object]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "OTRA_HOJA"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _ev(col: str, lit: str, scope: str = "component") -> LLMEvidenceItem:
    return LLMEvidenceItem(column=col, literal=lit, scope=scope)  # type: ignore[arg-type]


def test_api_failure_continues_other_rows_and_records_incident(tmp_path: Path) -> None:
    xlsx = _make_xlsx(
        [
            ["Posición", "Descripción", "Material", "Medida", "Cantidad", "Unidad"],
            ["A", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 20, "uds"],
            ["B", "FILA_FALLO_API", "8.8", "M12x50", 30, "uds"],
            ["C", "Arandela acero DIN 125 M10, 200HV", "acero", "M10", 40, "uds"],
        ]
    )

    def handler(row: SourceRow) -> LLMRowExtraction:
        if "FILA_FALLO_API" in row.descripcion:
            raise TimeoutError("Simulated API timeout")
        if "Arandela" in row.descripcion:
            return LLMRowExtraction(
                components=[
                    LLMRawComponent(
                        component_span="Arandela acero DIN 125 M10, 200HV",
                        role="primary",
                        attributes=LLMRawAttributes(
                            nombre=[_ev("DESCRIPCION", "Arandela")],
                            material=[_ev("DESCRIPCION", "acero")],
                            norma=[_ev("DESCRIPCION", "DIN 125")],
                            medida=[_ev("DESCRIPCION", "M10")],
                            calidad=[_ev("DESCRIPCION", "200HV")],
                        ),
                    )
                ]
            )
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    _, res = run_pipeline_from_excel(
        xlsx,
        extractor=FakeExtractor(handler),
        runs_dir=tmp_path,
    )
    assert res.rows_attempted == 3
    assert res.rows_succeeded == 2
    assert res.rows_failed == 1
    assert len(res.components) == 2
    assert all(c.status == ComponentStatus.RESUELTA for c in res.components)
    assert len(res.row_incidents) == 1
    assert res.row_incidents[0].code == ReviewReasonCode.EXTRACTION_FAILED
    assert res.row_incidents[0].item == "B"
    # Snapshot automático guardado e inmutable
    assert res.automatic_snapshot_path is not None
    assert Path(res.automatic_snapshot_path).exists()


def test_human_edit_revalidates_preserves_snapshot_and_missing_quality_exception(tmp_path: Path) -> None:
    xlsx = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["W-01", "Arandela plana DIN 125 M12, acero, cincada", "acero", "M12", 180, "uds"],
        ]
    )

    def handler(row: SourceRow) -> LLMRowExtraction:
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Arandela plana DIN 125 M12, acero, cincada",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Arandela plana")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 125")],
                        medida=[_ev("DESCRIPCION", "M12")],
                        acabado=[_ev("DESCRIPCION", "cincada")],
                    ),
                )
            ]
        )

    _, res = run_pipeline_from_excel(xlsx, extractor=FakeExtractor(handler), runs_dir=tmp_path)
    original_comp = res.components[0]
    assert original_comp.status == ComponentStatus.REVISION_MANUAL

    # Edición 1: comprador intenta resolver sin calidad y sin marcar excepción -> sigue en revisión
    still_blocked = apply_human_edit_and_revalidate(
        original_comp,
        {"material": "AC"},
        author="comprador_local",
        reason="Revisión inicial sin calidad",
        rules=RULES,
        policy=POLICY,
        allow_missing_quality_exception=False,
    )
    assert still_blocked.status == ComponentStatus.REVISION_MANUAL

    # Edición 2: comprador aprueba explícitamente la excepción de calidad ausente (regla §5)
    excepted = apply_human_edit_and_revalidate(
        original_comp,
        {},
        author="comprador_local",
        reason="Confirmado con ingeniería: arandela estándar sin grado requerido",
        rules=RULES,
        policy=POLICY,
        allow_missing_quality_exception=True,
    )
    assert excepted.status == ComponentStatus.RESUELTA
    assert excepted.resolution_origin == "human_exception"
    assert len(excepted.human_edits) == 1
    assert excepted.human_edits[0].before["status"] == "REVISION_MANUAL"
    assert excepted.human_edits[0].after["status"] == "RESUELTA"

    audit_file = append_human_edit_audit(
        res.run_id, excepted.component_id, excepted.human_edits[-1], runs_dir=tmp_path
    )
    assert audit_file.exists()

    # El snapshot automático en disco permanece intacto (REVISION_MANUAL, automatic, 0 ediciones)
    snap = RunResult.model_validate(
        json.loads(Path(res.automatic_snapshot_path).read_text(encoding="utf-8"))
    )
    assert snap.components[0].status == ComponentStatus.REVISION_MANUAL
    assert snap.components[0].resolution_origin == "automatic"
    assert snap.components[0].human_edits == []


def test_export_sheets_separation_and_formula_injection_sanitization(tmp_path: Path) -> None:
    assert sanitize_excel_value("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_excel_value("+1+1") == "'+1+1"
    assert sanitize_excel_value("-10") == "'-10"
    assert sanitize_excel_value("@SUM(A1)") == "'@SUM(A1)"
    assert sanitize_excel_value("ISO 4017") == "ISO 4017"

    xlsx = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["=1+1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
            ["2", "Arandela acero DIN 125 M10", "acero", "M10", 20, "uds"],
        ]
    )

    def handler(row: SourceRow) -> LLMRowExtraction:
        if "Arandela" in row.descripcion:
            return LLMRowExtraction(
                components=[
                    LLMRawComponent(
                        component_span="Arandela acero DIN 125 M10",
                        role="primary",
                        attributes=LLMRawAttributes(
                            nombre=[_ev("DESCRIPCION", "Arandela")],
                            material=[_ev("DESCRIPCION", "acero")],
                            norma=[_ev("DESCRIPCION", "DIN 125")],
                            medida=[_ev("DESCRIPCION", "M10")],
                        ),
                    )
                ]
            )
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    _, res = run_pipeline_from_excel(xlsx, extractor=FakeExtractor(handler), runs_dir=tmp_path)
    out_bytes = export_run_to_bytes(res)
    wb = openpyxl.load_workbook(io.BytesIO(out_bytes))
    assert wb.sheetnames == ["Resueltas", "Revision_manual", "Incidencias", "Traza"]
    # Resueltas: banner + header + 1 fila; ITEM '=1+1' escapado
    ws_res = wb["Resueltas"]
    assert ws_res.max_row == 3
    assert ws_res.cell(row=3, column=5).value == "'=1+1"
    # Revision_manual: banner + header + 1 fila (la arandela sin calidad)
    ws_rev = wb["Revision_manual"]
    assert ws_rev.max_row == 3
    wb.close()


def test_human_edit_preserves_ingestion_unit_row_composition_and_untouched_blockers(
    tmp_path: Path,
) -> None:
    # 1. Row with unauthorized unit 'kg' (GATE-ING-01) must NEVER become RESUELTA on human edit
    xlsx_kg = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["KG-1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "kg"],
        ]
    )

    def bolt_handler(row: SourceRow) -> LLMRowExtraction:
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    _, res_kg = run_pipeline_from_excel(xlsx_kg, extractor=FakeExtractor(bolt_handler), runs_dir=tmp_path)
    comp_kg = res_kg.components[0]
    assert comp_kg.status == ComponentStatus.REVISION_MANUAL
    assert comp_kg.unidad is None
    assert comp_kg.cantidad_final is None

    edited_kg = apply_human_edit_and_revalidate(
        comp_kg,
        {"acabado": "CINCADO", "multiplicador": 2},
        author="comprador_local",
        reason="Intento de editar acabado en fila con unidad kg",
        rules=RULES,
        policy=POLICY,
    )
    assert edited_kg.status == ComponentStatus.REVISION_MANUAL
    assert edited_kg.cantidad_final is None
    assert any(
        r.code == ReviewReasonCode.INVALID_QUANTITY and r.rule_ref == "GATE-ING-01"
        for r in edited_kg.review_reasons
    )

    # 2. Row with composition uncertainty (attribute=None) stays blocked when editing unrelated attribute
    xlsx_comp = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["SET-1", "Tornillo acero DIN 933 M10x40 mm, 8.8 con 2 tuercas", "acero", "M10x40", 10, "uds"],
        ]
    )
    _, res_comp = run_pipeline_from_excel(
        xlsx_comp, extractor=FakeExtractor(bolt_handler), runs_dir=tmp_path
    )
    comp_unc = res_comp.components[0]
    assert comp_unc.status == ComponentStatus.REVISION_MANUAL
    assert any(r.attribute is None for r in comp_unc.review_reasons)

    edited_unc = apply_human_edit_and_revalidate(
        comp_unc,
        {"acabado": "CINCADO"},
        author="comprador_local",
        reason="Solo se tocó el acabado, composición sigue incompleta",
        rules=RULES,
        policy=POLICY,
    )
    assert edited_unc.status == ComponentStatus.REVISION_MANUAL
    assert any(r.attribute is None for r in edited_unc.review_reasons)

    # 3. Unverified evidence on an untouched attribute ('medida') stays blocked when editing 'acabado'
    xlsx_unver = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["U-1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
        ]
    )

    def unver_handler(row: SourceRow) -> LLMRowExtraction:
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[
                            _ev("DESCRIPCION", "M10x40 mm"),
                            _ev("DESCRIPCION", "M99"),  # Hallucinated unverified measure
                        ],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    _, res_u = run_pipeline_from_excel(
        xlsx_unver, extractor=FakeExtractor(unver_handler), runs_dir=tmp_path
    )
    comp_u = res_u.components[0]
    assert comp_u.medida == "M10"
    assert comp_u.status == ComponentStatus.REVISION_MANUAL
    edited_u = apply_human_edit_and_revalidate(
        comp_u,
        {"acabado": "CINCADO"},
        author="comprador_local",
        reason="Edición solo de acabado sin resolver medida no verificada",
        rules=RULES,
        policy=POLICY,
    )
    assert edited_u.status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "medida"
        for r in edited_u.review_reasons
    )


def test_benchmark_fails_fast_on_unpriced_model_and_halts_on_unmeasured_cost(tmp_path: Path) -> None:
    import pytest

    from scripts.benchmark import run_benchmark

    xlsx_path = tmp_path / "bench.xlsx"
    xlsx_path.write_bytes(
        _make_xlsx(
            [
                ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
                ["1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["2", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["3", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["4", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
            ]
        )
    )

    calls = 0

    def counting_handler(row: SourceRow) -> LLMRowExtraction:
        nonlocal calls
        calls += 1
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    # 1. Unpriced model must fail fast BEFORE calling the extractor on any batch
    with pytest.raises(ValueError, match="no tiene tarifa configurada"):
        run_benchmark(
            rows=4,
            dataset_path=xlsx_path,
            batch_size=2,
            concurrency=1,
            max_budget_usd=1.0,
            model_id="unpriced-model-v99",
            output_dir=tmp_path / "out1",
            extractor=FakeExtractor(counting_handler),
        )
    assert calls == 0

    # 2. Non-positive budget must fail fast
    with pytest.raises(ValueError, match="max_budget_usd"):
        run_benchmark(
            rows=4,
            dataset_path=xlsx_path,
            batch_size=2,
            concurrency=1,
            max_budget_usd=0.0,
            model_id="claude-haiku-5-5",
            output_dir=tmp_path / "out2",
            extractor=FakeExtractor(counting_handler),
        )
    assert calls == 0

    # 3. Priced model whose extractor reports 0 tokens (unmeasured cost) must halt after batch 1
    report = run_benchmark(
        rows=4,
        dataset_path=xlsx_path,
        batch_size=2,
        concurrency=1,
        max_budget_usd=1.0,
        model_id="claude-haiku-5-5",
        output_dir=tmp_path / "out3",
        extractor=FakeExtractor(counting_handler),
    )
    assert report["rows_attempted"] == 2
    assert calls == 2
    assert report["completed_target_rows"] is False
    assert report["cost"]["measured"] is False
    assert report["cost"]["estimated_cost_usd"] is None
    assert report["stopped_reason"] is not None
    assert "medición de coste" in report["stopped_reason"].lower()


def test_human_edit_rejects_nonfinite_multipliers_and_overflow_quantities(tmp_path: Path) -> None:
    from src.validation import evaluate_policy_gate

    xlsx = _make_xlsx(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["NF-1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
        ]
    )

    def handler(row: SourceRow) -> LLMRowExtraction:
        return LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )

    _, res = run_pipeline_from_excel(xlsx, extractor=FakeExtractor(handler), runs_dir=tmp_path)
    base_comp = res.components[0]
    assert base_comp.status == ComponentStatus.RESUELTA

    for bad_mult in ("nan", "NaN", "inf", "-inf", "1e309", float("nan"), float("inf"), "1e308", True):
        edited = apply_human_edit_and_revalidate(
            base_comp,
            {"multiplicador": bad_mult},
            author="comprador_local",
            reason=f"Prueba de multiplicador no finito: {bad_mult}",
            rules=RULES,
            policy=POLICY,
        )
        assert edited.status == ComponentStatus.REVISION_MANUAL, f"Falló rechazo para {bad_mult!r}"
        assert edited.cantidad_final is None
        assert any(
            r.code == ReviewReasonCode.INVALID_QUANTITY and r.attribute == "cantidad_final"
            for r in edited.review_reasons
        )

    # Policy Gate must also independently reject nonfinite cantidad_final / multiplicador
    for bad_qty in (float("nan"), float("inf")):
        corrupted = base_comp.model_copy(deep=True)
        corrupted.cantidad_final = bad_qty
        corrupted.review_reasons = []
        evaluate_policy_gate(corrupted, RULES, POLICY)
        assert corrupted.status == ComponentStatus.REVISION_MANUAL


def test_benchmark_halts_when_usage_goes_missing_after_first_batch(tmp_path: Path) -> None:
    from scripts.benchmark import run_benchmark
    from src.extraction import adapt_llm_extraction

    xlsx_path = tmp_path / "bench6.xlsx"
    xlsx_path.write_bytes(
        _make_xlsx(
            [
                ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
                ["1", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["2", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["3", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["4", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["5", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
                ["6", "Tornillo acero DIN 933 M10x40 mm, 8.8", "acero", "M10x40", 10, "uds"],
            ]
        )
    )

    calls = 0

    def drop_usage_after_batch1(row: SourceRow):
        nonlocal calls
        calls += 1
        llm_out = LLMRowExtraction(
            components=[
                LLMRawComponent(
                    component_span="Tornillo acero DIN 933 M10x40 mm, 8.8",
                    role="primary",
                    attributes=LLMRawAttributes(
                        nombre=[_ev("DESCRIPCION", "Tornillo")],
                        material=[_ev("DESCRIPCION", "acero")],
                        norma=[_ev("DESCRIPCION", "DIN 933")],
                        medida=[_ev("DESCRIPCION", "M10x40 mm")],
                        calidad=[_ev("DESCRIPCION", "8.8")],
                    ),
                )
            ]
        )
        # Batch 1 (calls 1-2) reports real tokens; Batch 2 (calls 3-4) drops usage to 0
        if calls <= 2:
            return adapt_llm_extraction(row, llm_out, input_tokens=400, output_tokens=120)
        return adapt_llm_extraction(row, llm_out, input_tokens=0, output_tokens=0)

    report = run_benchmark(
        rows=6,
        dataset_path=xlsx_path,
        batch_size=2,
        concurrency=1,
        max_budget_usd=5.0,
        model_id="claude-haiku-5-5",
        output_dir=tmp_path / "out_batch2",
        extractor=FakeExtractor(drop_usage_after_batch1),
    )
    # Batch 1 (rows 1-2) ran with usage; Batch 2 (rows 3-4) missed usage -> Batch 3 (rows 5-6) NEVER runs
    assert calls == 4
    assert report["rows_attempted"] == 4
    assert report["completed_target_rows"] is False
    assert report["cost"]["measured"] is False
    assert report["cost"]["estimated_cost_usd"] is None
    assert report["stopped_reason"] is not None
    assert "[2:4]" in report["stopped_reason"]
