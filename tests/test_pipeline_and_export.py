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
