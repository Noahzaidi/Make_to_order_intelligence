"""Unit tests for deterministic MTO Excel ingestion and header detection."""

from __future__ import annotations

import io

import openpyxl
import pytest

from src.ingestion import IngestionError, ingest_excel


def _make_xlsx_bytes(rows: list[list[object]], sheet_name: str = "MTO") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_displaced_header_accents_spaces_and_empty_rows() -> None:
    data = _make_xlsx_bytes(
        [
            ["MTO PROYECTO X"],
            [None, None, None, None, None, None],
            ["  Ítem ", "  Descripción  ", "Material", "Medida", "Cant.", "Ud."],
            [1, "Tornillo DIN 933 M10x40", "8.8", "M10x40", 50, "uds"],
            [None, None, None, None, None, None],  # fila totalmente vacía -> omitida
            [1, "Tuerca DIN 934 M10", "8", "M10", 100, "UDS"],  # ITEM repetido -> ID distinto
            [2, "Fila parcial sin cantidad", "", "M12", None, "uds"],  # parcial -> registrada con error
        ]
    )
    res = ingest_excel(data)
    assert res.header_row_number == 3
    assert res.empty_rows_skipped == 1
    assert len(res.rows) == 3
    # Preserva orden y números de fila reales
    assert [r.row_number for r in res.rows] == [4, 6, 7]
    # IDs estables independientes de ITEM repetido
    assert res.rows[0].item == "1" and res.rows[1].item == "1"
    assert res.rows[0].source_id != res.rows[1].source_id
    # Fila parcial conservada con error explícito
    assert len(res.rows[2].ingestion_errors) >= 1


def test_invalid_quantities_and_unauthorized_units_flagged() -> None:
    data = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["A", "Tornillo M10x40", -5, "uds"],
            ["B", "Tornillo M10x40", 0, "uds"],
            ["C", "Tornillo M10x40", 10, "kg"],
            ["D", "Tornillo M10x40", "abc", "uds"],
        ]
    )
    res = ingest_excel(data)
    assert len(res.rows) == 4
    for r in res.rows:
        assert r.ingestion_errors, f"Se esperaba error de ingesta en {r.item}"
    assert "no compatible" in res.rows[2].ingestion_errors[0].lower()


def test_missing_essential_column_raises_actionable_error() -> None:
    data = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL"],
            [1, "Tornillo DIN 933 M10x40", "8.8"],
        ]
    )
    with pytest.raises(IngestionError) as exc_info:
        ingest_excel(data)
    msg = str(exc_info.value)
    assert "CANT." in msg or "UD" in msg
