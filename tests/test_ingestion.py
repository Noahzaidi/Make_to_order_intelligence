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


def _rewrite_sheet1_xml(xlsx_bytes: bytes, replacer) -> bytes:
    import zipfile

    in_buf = io.BytesIO(xlsx_bytes)
    out_buf = io.BytesIO()
    changed = False
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                old_xml = content.decode("utf-8")
                new_xml = replacer(old_xml)
                assert new_xml != old_xml, "XML rewrite had no effect"
                changed = True
                content = new_xml.encode("utf-8")
            zout.writestr(item, content)
    assert changed
    return out_buf.getvalue()


def test_huge_declared_dimension_rejected_before_allocation() -> None:
    import re

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", 10, "uds"],
        ]
    )
    # 1,048,576 x 16,384 = 17.18 billion declared cells inside a ~5 KB workbook
    bomb = _rewrite_sheet1_xml(
        base,
        lambda xml: re.sub(r"<dimension\b[^>]*/>", '<dimension ref="A1:XFD1048576" />', xml),
    )
    assert len(bomb) < 10_000
    with pytest.raises(IngestionError) as exc_info:
        ingest_excel(bomb)
    assert "límite máximo" in str(exc_info.value).lower()


def test_missing_dimension_enforces_row_col_cell_and_sparse_far_cell_limits() -> None:
    import re

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", "acero", "M10x40", 10, "uds"],
            ["2", "Tornillo DIN 933 M12x50", "acero", "M12x50", 20, "uds"],
            ["3", "Tornillo DIN 933 M14x60", "acero", "M14x60", 30, "uds"],
            ["4", "Tornillo DIN 933 M16x70", "acero", "M16x70", 40, "uds"],
        ]
    )
    no_dim = _rewrite_sheet1_xml(
        base,
        lambda xml: re.sub(r"<dimension\b[^>]*/>", "", xml),
    )
    # Verify <dimension> was truly stripped (ws.max_row is None in read_only mode)
    wb_check = openpyxl.load_workbook(io.BytesIO(no_dim), read_only=True)
    assert wb_check.active.max_row is None
    wb_check.close()

    # Normal limits succeed
    ok = ingest_excel(no_dim)
    assert len(ok.rows) == 4
    # Row limit enforced without <dimension>
    with pytest.raises(IngestionError, match="filas"):
        ingest_excel(no_dim, max_rows=3)
    # Column limit enforced without <dimension>
    with pytest.raises(IngestionError, match="columnas"):
        ingest_excel(no_dim, max_cols=4)
    # Cell-count limit enforced without <dimension>
    with pytest.raises(IngestionError, match="celdas"):
        ingest_excel(no_dim, max_cells=12)

    # Sparse workbook without <dimension> placing a single far-away cell at XFD1048576
    sparse_far = _rewrite_sheet1_xml(
        no_dim,
        lambda xml: xml.replace(
            "</sheetData>",
            '<row r="1048576"><c r="XFD1048576"><v>1</v></c></row></sheetData>',
        ),
    )
    with pytest.raises(IngestionError, match="filas"):
        ingest_excel(sparse_far)
