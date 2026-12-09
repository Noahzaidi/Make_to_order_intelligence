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


def test_truncated_declared_dimension_imports_all_actual_rows_and_enforces_limits() -> None:
    import re

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", 10, "uds"],
            ["2", "Tuerca DIN 934 M10", 20, "uds"],
        ]
    )
    # Workbook has 3 actual rows (header + 2 data rows) but declares <dimension ref="A1:D2" />
    truncated = _rewrite_sheet1_xml(
        base,
        lambda xml: re.sub(r"<dimension\b[^>]*/>", '<dimension ref="A1:D2" />', xml),
    )
    res = ingest_excel(truncated)
    assert len(res.rows) == 2
    assert [r.item for r in res.rows] == ["1", "2"]
    assert [r.row_number for r in res.rows] == [2, 3]

    # Actual row count (3) must still be enforced even when declared dimension claims only 2 rows
    with pytest.raises(IngestionError, match="filas"):
        ingest_excel(truncated, max_rows=2)


def test_shared_strings_archive_expansion_rejected_before_openpyxl_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zipfile

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", 10, "uds"],
        ]
    )
    # Inject a highly compressible >2M-char xl/sharedStrings.xml (~10-16 KB compressed archive)
    big_shared = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
        "<si><t>" + ("A" * 2_200_000) + "</t></si></sst>"
    ).encode("utf-8")
    in_buf = io.BytesIO(base)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/sharedStrings.xml", big_shared)
    bomb = out_buf.getvalue()
    assert len(bomb) < 25_000

    # Ensure openpyxl.load_workbook is NEVER reached before archive expansion limits reject the file
    def _must_not_load(*args, **kwargs):
        raise AssertionError("openpyxl.load_workbook should not be called on oversized archive")

    monkeypatch.setattr(openpyxl, "load_workbook", _must_not_load)

    with pytest.raises(IngestionError, match="sharedStrings|expansión|descomprimido"):
        ingest_excel(bomb, max_cells=8)

    with pytest.raises(IngestionError, match="sharedStrings|expansión|descomprimido"):
        ingest_excel(bomb)


def test_renamed_shared_strings_in_content_types_enforces_shared_strings_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zipfile

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", 10, "uds"],
        ]
    )
    # Relocate shared strings table to xl/alternate.xml (11 MiB > 10 MiB default sharedStrings limit,
    # stored uncompressed so total archive is ~11 MiB < 50 MiB overall limit and ratio ~1x).
    relocated_payload = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
        "<si><t>" + ("B" * (11 * 1024 * 1024)) + "</t></si></sst>"
    ).encode("utf-8")
    override_tag = (
        '<Override PartName="/xl/alternate.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
    )

    in_buf = io.BytesIO(base)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_STORED
    ) as zout:
        for item in zin.infolist():
            content = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                xml = content.decode("utf-8")
                assert "</Types>" in xml
                content = xml.replace("</Types>", f"{override_tag}</Types>").encode("utf-8")
            zout.writestr(item.filename, content)
        zout.writestr("xl/alternate.xml", relocated_payload)
    relocated_xlsx = out_buf.getvalue()

    def _must_not_load(*args, **kwargs):
        raise AssertionError("openpyxl.load_workbook should not be called on >10 MiB sharedStrings")

    monkeypatch.setattr(openpyxl, "load_workbook", _must_not_load)

    with pytest.raises(IngestionError, match="sharedStrings"):
        ingest_excel(relocated_xlsx)


def test_conflicting_duplicate_and_case_colliding_manifests_rejected_before_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zipfile

    base = _make_xlsx_bytes(
        [
            ["ITEM", "DESCRIPCION", "CANT.", "UD"],
            ["1", "Tornillo DIN 933 M10x40", 10, "uds"],
        ]
    )
    table_4kib = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
        "<si><t>" + ("C" * 4096) + "</t></si></sst>"
    ).encode("utf-8")
    override_tag = (
        '<Override PartName="/xl/alternate.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
    )

    def _build_with_manifests(decoy_name: str) -> bytes:
        import warnings

        in_buf = io.BytesIO(base)
        out_buf = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
                out_buf, "w", compression=zipfile.ZIP_DEFLATED
            ) as zout:
                orig_ct = zin.read("[Content_Types].xml")
                real_ct = orig_ct.decode("utf-8").replace("</Types>", f"{override_tag}</Types>").encode("utf-8")
                # Write decoy manifest FIRST (omits sharedStrings override), real manifest SECOND
                zout.writestr(decoy_name, orig_ct)
                for item in zin.infolist():
                    if item.filename == "[Content_Types].xml":
                        zout.writestr("[Content_Types].xml", real_ct)
                    else:
                        zout.writestr(item, zin.read(item.filename))
                zout.writestr("xl/alternate.xml", table_4kib)
        return out_buf.getvalue()

    def _must_not_load(*args, **kwargs):
        raise AssertionError("openpyxl.load_workbook should not be called on conflicting archive")

    monkeypatch.setattr(openpyxl, "load_workbook", _must_not_load)

    # 1. Differently capitalized decoy manifest '[content_types].xml' + real '[Content_Types].xml'
    case_decoy = _build_with_manifests("[content_types].xml")
    with pytest.raises(IngestionError, match="duplicadas|colisión|conflicto"):
        ingest_excel(case_decoy, max_shared_strings_bytes=1024)

    # 2. Duplicate exact-name '[Content_Types].xml' entries
    dup_manifest = _build_with_manifests("[Content_Types].xml")
    with pytest.raises(IngestionError, match="duplicadas|colisión|conflicto"):
        ingest_excel(dup_manifest, max_shared_strings_bytes=1024)

    # 3. Case-colliding non-manifest archive entries
    in_buf = io.BytesIO(base)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/extra.xml", b"<x/>")
        zout.writestr("xl/EXTRA.xml", b"<x/>")
    with pytest.raises(IngestionError, match="duplicadas|colisión"):
        ingest_excel(out_buf.getvalue())

    # 4. Single non-canonical manifest name '[content_types].xml' only
    in_buf2 = io.BytesIO(base)
    out_buf2 = io.BytesIO()
    with zipfile.ZipFile(in_buf2, "r") as zin, zipfile.ZipFile(
        out_buf2, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            target_name = "[content_types].xml" if item.filename == "[Content_Types].xml" else item.filename
            zout.writestr(target_name, zin.read(item.filename))
    with pytest.raises(IngestionError, match="no canónico"):
        ingest_excel(out_buf2.getvalue())
