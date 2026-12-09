"""Exportación a Excel XLSX con separación estricta de materiales listos y bloqueados.

Genera las hojas:
- Resueltas: solo componentes en estado RESUELTA (con aviso si su set está incompleto).
- Revision_manual: componentes bloqueados con motivos y política/regla aplicable.
- Incidencias: incidencias a nivel de fila (0 componentes, fallos API, ingesta inválida).
- Traza: trazabilidad detallada atributo por atributo y auditoría de ediciones humanas.

Escapa celdas de texto que comiencen por '=', '+', '-', '@', tab o CR para evitar
inyección de fórmulas en Excel.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Optional, Union

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src.schemas import ComponentStatus, NormalizedComponent, RunResult

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_excel_value(value: Any) -> Any:
    """Neutraliza prefijos de fórmula en cadenas para evitar ejecución en Excel."""
    if isinstance(value, str) and value and value[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _style_header_row(ws: openpyxl.worksheet.worksheet.Worksheet, row_idx: int) -> None:
    fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
    font = Font(bold=True, color="FFFFFF", size=10)
    for cell in ws[row_idx]:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)


def _auto_fit_columns(ws: openpyxl.worksheet.worksheet.Worksheet, max_width: int = 48) -> None:
    for col_idx, column_cells in enumerate(ws.columns, start=1):
        lengths = [len(str(c.value)) for c in column_cells if c.value is not None]
        width = min(max(lengths, default=10) + 3, max_width)
        ws.column_dimensions[get_column_letter(col_idx)].width = max(width, 10)


def _component_to_row(comp: NormalizedComponent) -> list[Any]:
    reasons_text = " | ".join(
        f"[{r.code.value}{':' + r.attribute if r.attribute else ''}] {r.message}"
        for r in comp.review_reasons
    )
    set_warning = (
        ""
        if comp.set_ready
        else "AVISO: set incompleto (existen componentes hermanos pendientes o incidencias en la fila)"
    )
    return [
        sanitize_excel_value(comp.source_id),
        sanitize_excel_value(comp.component_id),
        sanitize_excel_value(comp.sheet),
        comp.row_number,
        sanitize_excel_value(comp.item or ""),
        sanitize_excel_value(comp.role),
        sanitize_excel_value(comp.nombre or ""),
        sanitize_excel_value(comp.material or ""),
        sanitize_excel_value(comp.calidad or ""),
        sanitize_excel_value(comp.grupo_calidad or ""),
        sanitize_excel_value(comp.calidad_original or ""),
        sanitize_excel_value(comp.medida or ""),
        sanitize_excel_value(comp.longitud or ""),
        sanitize_excel_value(comp.unidad_longitud or ""),
        sanitize_excel_value(comp.norma or ""),
        sanitize_excel_value(comp.norma_original or ""),
        sanitize_excel_value("" if comp.acabado is None else comp.acabado),
        comp.cantidad_original,
        comp.multiplicador,
        comp.cantidad_final,
        sanitize_excel_value(comp.unidad or ""),
        comp.status.value,
        comp.resolution_origin,
        "SI" if comp.set_ready else "NO",
        sanitize_excel_value(set_warning),
        sanitize_excel_value(reasons_text),
        sanitize_excel_value(comp.policy_version),
        sanitize_excel_value(comp.rules_version),
    ]


_MATERIAL_HEADERS: list[str] = [
    "source_id",
    "component_id",
    "hoja",
    "fila_excel",
    "ITEM",
    "rol",
    "Nombre",
    "Material",
    "Calidad",
    "Grupo_Calidad",
    "Calidad_Original",
    "Medida",
    "Longitud",
    "Unidad_Longitud",
    "Norma",
    "Norma_Original",
    "Acabado",
    "Cantidad_Original",
    "Multiplicador",
    "Cantidad_Final",
    "Unidad",
    "Estado",
    "Origen_Resolucion",
    "Set_Completo",
    "Aviso_Set",
    "Motivos_Revision",
    "policy_version",
    "rules_version",
]


def build_export_workbook(run_result: RunResult) -> openpyxl.Workbook:
    """Construye el libro XLSX en memoria sin mezclar líneas RESUELTA y REVISION_MANUAL."""
    wb = openpyxl.Workbook()

    banner = (
        f"EXPORTACION DE MATERIALES NORMALIZADOS (NO ES UNA RFQ NI AUTORIZA COMPRA) | "
        f"run_id={run_result.run_id} | modelo={run_result.model_id} | "
        f"policy={run_result.policy_version} | rules={run_result.rules_version}"
    )

    # Hoja 1: Resueltas
    ws_res = wb.active
    ws_res.title = "Resueltas"
    ws_res.append([sanitize_excel_value(banner)])
    ws_res["A1"].font = Font(italic=True, color="444444", size=9)
    ws_res.append(_MATERIAL_HEADERS)
    _style_header_row(ws_res, 2)

    resueltas = [c for c in run_result.components if c.status == ComponentStatus.RESUELTA]
    for comp in resueltas:
        ws_res.append(_component_to_row(comp))
    ws_res.freeze_panes = "A3"
    _auto_fit_columns(ws_res)

    # Hoja 2: Revision_manual
    ws_rev = wb.create_sheet("Revision_manual")
    ws_rev.append([sanitize_excel_value(banner)])
    ws_rev["A1"].font = Font(italic=True, color="444444", size=9)
    ws_rev.append(_MATERIAL_HEADERS)
    _style_header_row(ws_rev, 2)

    pendientes = [c for c in run_result.components if c.status == ComponentStatus.REVISION_MANUAL]
    for comp in pendientes:
        ws_rev.append(_component_to_row(comp))
    ws_rev.freeze_panes = "A3"
    _auto_fit_columns(ws_rev)

    # Hoja 3: Incidencias
    ws_inc = wb.create_sheet("Incidencias")
    ws_inc.append([sanitize_excel_value(banner)])
    ws_inc["A1"].font = Font(italic=True, color="444444", size=9)
    ws_inc.append(
        ["source_id", "hoja", "fila_excel", "ITEM", "codigo", "mensaje", "celdas_originales"]
    )
    _style_header_row(ws_inc, 2)
    for inc in run_result.row_incidents:
        ws_inc.append(
            [
                sanitize_excel_value(inc.source_id),
                sanitize_excel_value(inc.sheet),
                inc.row_number,
                sanitize_excel_value(inc.item or ""),
                inc.code.value,
                sanitize_excel_value(inc.message),
                sanitize_excel_value(str(inc.raw_cells)),
            ]
        )
    ws_inc.freeze_panes = "A3"
    _auto_fit_columns(ws_inc)

    # Hoja 4: Traza
    ws_traza = wb.create_sheet("Traza")
    ws_traza.append([sanitize_excel_value(banner)])
    ws_traza["A1"].font = Font(italic=True, color="444444", size=9)
    ws_traza.append(
        [
            "source_id",
            "component_id",
            "ITEM",
            "atributo",
            "literales_origen",
            "evidencia_verificada",
            "regla_o_politica",
            "valor_normalizado",
            "nota",
            "ediciones_humanas",
        ]
    )
    _style_header_row(ws_traza, 2)
    for comp in run_result.components:
        edits_summary = " | ".join(
            f"{e.timestamp_utc} [{e.author}]: {e.reason}" for e in comp.human_edits
        )
        for step in comp.trace:
            ws_traza.append(
                [
                    sanitize_excel_value(comp.source_id),
                    sanitize_excel_value(comp.component_id),
                    sanitize_excel_value(comp.item or ""),
                    step.attribute,
                    sanitize_excel_value(", ".join(step.raw_literals)),
                    "" if step.evidence_verified is None else ("SI" if step.evidence_verified else "NO"),
                    sanitize_excel_value(step.rule_or_policy),
                    sanitize_excel_value("" if step.normalized_value is None else step.normalized_value),
                    sanitize_excel_value(step.note or ""),
                    sanitize_excel_value(edits_summary),
                ]
            )
    ws_traza.freeze_panes = "A3"
    _auto_fit_columns(ws_traza)

    return wb


def export_run_to_bytes(run_result: RunResult) -> bytes:
    """Devuelve el archivo XLSX como bytes (útil para descarga en Streamlit)."""
    wb = build_export_workbook(run_result)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def export_run_to_file(run_result: RunResult, output_path: Union[str, Path]) -> Path:
    """Escribe el archivo XLSX en disco."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb = build_export_workbook(run_result)
    wb.save(target)
    wb.close()
    return target
