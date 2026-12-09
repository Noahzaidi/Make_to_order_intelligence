"""Ingesta determinista de ficheros Excel MTO.

Detecta la fila de cabecera mediante alias normalizados (sin posición fija),
conserva todas las celdas originales y el orden de origen, omite únicamente
filas totalmente vacías y valida cantidades positivas y unidades físicas.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Optional, Union

import openpyxl

from src.schemas import SourceRow

HEADER_ALIASES: dict[str, set[str]] = {
    "ITEM": {"ITEM", "POS", "POSICION", "LINEA", "LINE", "NO", "NUM", "NUMERO", "ID"},
    "DESCRIPCION": {
        "DESCRIPCION",
        "DESCRIPTION",
        "DESC",
        "DESCRIPCION MATERIAL",
        "MATERIAL DESCRIPTION",
        "CONCEPTO",
    },
    "MATERIAL": {"MATERIAL", "MAT", "MATERIAL CALIDAD", "CALIDAD MATERIAL"},
    "MEDIDA": {"MEDIDA", "MEDIDAS", "SIZE", "DIMENSION", "DIMENSIONES", "DIAMETRO"},
    "CANT.": {"CANT", "CANTIDAD", "QTY", "QUANTITY", "CANT TOTAL", "CANTIDAD TOTAL"},
    "UD": {"UD", "UDS", "UND", "UNDS", "UNIDAD", "UNIDADES", "UNIT", "UNITS", "UOM", "UM"},
}

ESSENTIAL_COLUMNS: tuple[str, ...] = ("DESCRIPCION", "CANT.", "UD")

VALID_COUNT_UNITS: dict[str, str] = {
    "UD": "uds",
    "UDS": "uds",
    "UND": "uds",
    "UNDS": "uds",
    "U": "uds",
    "UN": "uds",
    "UNIDAD": "uds",
    "UNIDADES": "uds",
    "UNIT": "uds",
    "UNITS": "uds",
    "EA": "uds",
    "EACH": "uds",
    "PC": "uds",
    "PCS": "uds",
    "PZA": "uds",
    "PZAS": "uds",
    "PIEZA": "uds",
    "PIEZAS": "uds",
    "SET": "sets",
    "SETS": "sets",
    "CJTO": "sets",
    "CJTOS": "sets",
    "CONJUNTO": "sets",
    "CONJUNTOS": "sets",
    "JGO": "sets",
    "JUEGO": "sets",
    "JUEGOS": "sets",
    "NO": "uds",
    "NOS": "uds",
}


class IngestionError(ValueError):
    """Error accionable cuando el Excel no tiene una cabecera válida o faltan columnas esenciales."""


@dataclass
class IngestionResult:
    """Resultado de ingesta de un libro Excel MTO."""

    sheet_name: str
    header_row_number: int
    column_mapping: dict[str, int]  # canonical_name -> 0-based col index
    raw_headers: list[str]
    rows: list[SourceRow]
    empty_rows_skipped: int
    warnings: list[str]


def normalize_header_text(value: Any) -> str:
    """Normaliza encabezados: sin tildes, mayúsculas, espacios colapsados y sin puntuación final."""
    if value is None:
        return ""
    text = str(value).strip()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.upper()
    text = re.sub(r"[./\\\-_:;]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _match_header_row(row_values: tuple[Any, ...]) -> dict[str, int]:
    """Intenta mapear una fila candidata a columnas canónicas sin adivinar posiciones."""
    mapping: dict[str, int] = {}
    for col_idx, raw_val in enumerate(row_values):
        norm = normalize_header_text(raw_val)
        if not norm:
            continue
        for canonical, aliases in HEADER_ALIASES.items():
            if norm in aliases and canonical not in mapping:
                mapping[canonical] = col_idx
                break
    return mapping


def _stringify_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _parse_quantity(value: Any) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """Valida cantidad numérica positiva sin redondeos ni conversiones silenciosas."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None, "Cantidad ausente en columna CANT."

    raw_str = _stringify_cell(value)
    if isinstance(value, bool):
        return None, raw_str, f"Cantidad inválida (booleano): '{raw_str}'"

    if isinstance(value, (int, float)):
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            return None, raw_str, f"Cantidad no numérica: '{raw_str}'"
        if num <= 0:
            return None, raw_str, f"Cantidad debe ser positiva (> 0): '{raw_str}'"
        return num, raw_str, None

    cleaned = raw_str.replace(" ", "")
    # Aceptar decimal con coma solo si no hay ambigüedad de miles (p. ej. '12,5')
    if "," in cleaned and "." not in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) != 3:
            cleaned = f"{parts[0]}.{parts[1]}"
        else:
            return None, raw_str, f"Formato numérico ambiguo en CANT.: '{raw_str}'"

    try:
        num = float(cleaned)
    except ValueError:
        return None, raw_str, f"Cantidad no numérica en CANT.: '{raw_str}'"

    if math.isnan(num) or math.isinf(num) or num <= 0:
        return None, raw_str, f"Cantidad debe ser positiva (> 0): '{raw_str}'"
    return num, raw_str, None


def _parse_unit(value: Any) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Valida unidad física compatible con conteo de unidades/conjuntos sin convertir unidades no autorizadas."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None, "Unidad ausente en columna UD."
    raw_str = str(value).strip()
    norm = normalize_header_text(raw_str)
    if norm in VALID_COUNT_UNITS:
        # Conservamos la unidad normalizada legible ('uds' o 'sets') y preservamos raw
        return raw_str.lower() if norm in {"UD", "UDS"} else VALID_COUNT_UNITS[norm], raw_str, None
    return (
        None,
        raw_str,
        (
            f"Unidad '{raw_str}' no compatible con unidades físicas de conteo "
            "(no se realizan conversiones no autorizadas)."
        ),
    )


def _make_source_id(sheet: str, row_number: int, row_index: int) -> str:
    digest = hashlib.sha1(f"{sheet}|{row_number}|{row_index}".encode("utf-8")).hexdigest()[:8]
    safe_sheet = re.sub(r"[^A-Za-z0-9_-]+", "_", sheet).strip("_") or "SHEET"
    return f"{safe_sheet}_R{row_number:04d}_{digest}"


DEFAULT_MAX_ROWS = 50_000
DEFAULT_MAX_COLS = 100
DEFAULT_MAX_CELLS = 2_000_000
DEFAULT_MAX_ARCHIVE_ENTRIES = 1_000
DEFAULT_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_SHARED_STRINGS_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_EXPANSION_RATIO = 50.0
_RATIO_CHECK_MIN_BYTES = 256 * 1024


_SHARED_STRINGS_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedstrings+xml"
)
_MAX_CONTENT_TYPES_BYTES = 1024 * 1024  # 1 MiB cap on [Content_Types].xml itself


def _normalize_zip_part_name(name: str) -> str:
    import posixpath

    cleaned = name.strip().replace("\\", "/").lstrip("/")
    return posixpath.normpath(cleaned).lower() if cleaned else ""


def _discover_shared_string_targets(
    zf: Any,
    infos: list[Any],
    max_ct_bytes: int,
) -> tuple[set[str], set[str]]:
    """Identifica rutas y extensiones de tablas sharedStrings desde el manifiesto canónico [Content_Types].xml."""
    import urllib.parse
    import xml.etree.ElementTree as ET

    shared_paths: set[str] = set()
    shared_exts: set[str] = set()

    ct_matches = [
        info for info in infos if _normalize_zip_part_name(info.filename) == "[content_types].xml"
    ]
    if len(ct_matches) > 1:
        raise IngestionError(
            "El archivo Excel contiene múltiples manifiestos [Content_Types].xml en conflicto."
        )
    if not ct_matches:
        return shared_paths, shared_exts

    ct_info = ct_matches[0]
    if ct_info.filename != "[Content_Types].xml":
        raise IngestionError(
            f"Manifiesto no canónico en el archivo Excel: '{ct_info.filename}' "
            "(se requiere '[Content_Types].xml')."
        )

    limit = min(_MAX_CONTENT_TYPES_BYTES, max_ct_bytes)
    if ct_info.file_size > limit:
        raise IngestionError(
            f"[Content_Types].xml excede el límite máximo permitido ({ct_info.file_size:,} > {limit:,} bytes)."
        )

    with zf.open(ct_info, "r") as member:
        ct_bytes = member.read(limit + 1)
    if len(ct_bytes) > limit:
        raise IngestionError(
            f"[Content_Types].xml excede el límite máximo permitido (> {limit:,} bytes)."
        )

    try:
        root = ET.fromstring(ct_bytes)
    except ET.ParseError as exc:
        raise IngestionError(f"[Content_Types].xml malformado en el libro Excel: {exc}") from exc

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        ctype = (elem.attrib.get("ContentType") or "").strip().lower()
        if ctype != _SHARED_STRINGS_CONTENT_TYPE:
            continue
        if tag == "override":
            raw_part = elem.attrib.get("PartName") or ""
            for candidate in (raw_part, urllib.parse.unquote(raw_part)):
                norm = _normalize_zip_part_name(candidate)
                if norm:
                    shared_paths.add(norm)
        elif tag == "default":
            ext = (elem.attrib.get("Extension") or "").strip().lstrip(".").lower()
            if ext:
                shared_exts.add(ext)

    return shared_paths, shared_exts


def _is_shared_strings_entry(
    filename: str,
    shared_paths: set[str],
    shared_exts: set[str],
) -> bool:
    norm = _normalize_zip_part_name(filename)
    if norm in shared_paths or norm.endswith("sharedstrings.xml"):
        return True
    return any(norm.endswith(f".{ext}") for ext in shared_exts)


def _validate_xlsx_archive(
    archive_source: Union[str, Path, BinaryIO],
    *,
    archive_size: int,
    max_cells: int,
    max_archive_entries: int = DEFAULT_MAX_ARCHIVE_ENTRIES,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_shared_strings_bytes: int = DEFAULT_MAX_SHARED_STRINGS_BYTES,
    max_expansion_ratio: float = DEFAULT_MAX_EXPANSION_RATIO,
) -> None:
    """Valida expansión del contenedor ZIP/.xlsx y tablas sharedStrings ANTES de cargar openpyxl."""
    import zipfile

    effective_shared_strings_bytes = min(
        max_shared_strings_bytes, max(64 * 1024, max_cells * 4_096)
    )
    effective_uncompressed_bytes = min(
        max_uncompressed_bytes, max(128 * 1024, max_cells * 8_192)
    )

    try:
        with zipfile.ZipFile(archive_source, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_archive_entries:
                raise IngestionError(
                    f"El archivo Excel excede el límite máximo de entradas internas "
                    f"({len(infos):,} > {max_archive_entries:,})."
                )

            # Rechazar nombres duplicados o en colisión (mayúsculas/rutas) para evitar manifiestos señuelo
            seen_norm_names: dict[str, str] = {}
            for info in infos:
                if info.is_dir():
                    continue
                norm_name = _normalize_zip_part_name(info.filename)
                if norm_name in seen_norm_names:
                    raise IngestionError(
                        "El archivo Excel contiene entradas duplicadas o en colisión: "
                        f"'{seen_norm_names[norm_name]}' y '{info.filename}'."
                    )
                seen_norm_names[norm_name] = info.filename

            shared_paths, shared_exts = _discover_shared_string_targets(
                zf, infos, effective_uncompressed_bytes
            )

            # 1. Comprobación rápida de cabeceras antes de descomprimir
            declared_total = 0
            declared_shared = 0
            for info in infos:
                declared_total += max(0, info.file_size)
                if _is_shared_strings_entry(info.filename, shared_paths, shared_exts):
                    declared_shared += max(0, info.file_size)
                if declared_shared > effective_shared_strings_bytes:
                    raise IngestionError(
                        "La tabla sharedStrings excede el límite máximo de memoria permitido "
                        f"({declared_shared:,} > {effective_shared_strings_bytes:,} bytes)."
                    )
                if declared_total > effective_uncompressed_bytes:
                    raise IngestionError(
                        "El tamaño descomprimido del libro Excel excede el límite permitido "
                        f"({declared_total:,} > {effective_uncompressed_bytes:,} bytes)."
                    )

            # 2. Verificación en streaming de bytes descomprimidos reales (inmune a cabeceras falsas)
            actual_total = 0
            actual_shared = 0
            base_compressed = max(archive_size, 1)
            for info in infos:
                if info.is_dir():
                    continue
                is_shared = _is_shared_strings_entry(info.filename, shared_paths, shared_exts)
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(65_536)
                        if not chunk:
                            break
                        n = len(chunk)
                        actual_total += n
                        if is_shared:
                            actual_shared += n
                            if actual_shared > effective_shared_strings_bytes:
                                raise IngestionError(
                                    "La tabla sharedStrings excede el límite máximo de memoria permitido "
                                    f"(> {effective_shared_strings_bytes:,} bytes)."
                                )
                        if actual_total > effective_uncompressed_bytes:
                            raise IngestionError(
                                "El tamaño descomprimido del libro Excel excede el límite permitido "
                                f"(> {effective_uncompressed_bytes:,} bytes)."
                            )
                        if (
                            actual_total > _RATIO_CHECK_MIN_BYTES
                            and (actual_total / base_compressed) > max_expansion_ratio
                        ):
                            raise IngestionError(
                                "El libro Excel presenta una relación de expansión anómala "
                                f"({actual_total / base_compressed:.1f}x > {max_expansion_ratio:.1f}x)."
                            )
    except zipfile.BadZipFile as exc:
        raise IngestionError(f"El archivo no es un libro Excel (.xlsx) válido: {exc}") from exc


def _validate_worksheet_limits(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    *,
    max_rows: int,
    max_cols: int,
    max_cells: int,
) -> None:
    """Valida dimensiones declaradas de la hoja antes de iterar celdas para evitar agotamiento de memoria."""
    declared_rows = ws.max_row
    declared_cols = ws.max_column
    if declared_rows is not None and declared_rows > max_rows:
        raise IngestionError(
            f"La hoja '{ws.title}' excede el límite máximo de filas permitido "
            f"({declared_rows:,} > {max_rows:,})."
        )
    if declared_cols is not None and declared_cols > max_cols:
        raise IngestionError(
            f"La hoja '{ws.title}' excede el límite máximo de columnas permitido "
            f"({declared_cols:,} > {max_cols:,})."
        )
    if (
        declared_rows is not None
        and declared_cols is not None
        and (declared_rows * declared_cols) > max_cells
    ):
        raise IngestionError(
            f"La hoja '{ws.title}' excede el límite máximo de celdas permitido "
            f"({declared_rows * declared_cols:,} > {max_cells:,})."
        )


def ingest_excel(
    source: Union[str, Path, bytes, BinaryIO],
    sheet_name: Optional[str] = None,
    max_header_scan_rows: int = 30,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_cols: int = DEFAULT_MAX_COLS,
    max_cells: int = DEFAULT_MAX_CELLS,
    max_uncompressed_bytes: int = DEFAULT_MAX_UNCOMPRESSED_BYTES,
    max_shared_strings_bytes: int = DEFAULT_MAX_SHARED_STRINGS_BYTES,
    max_expansion_ratio: float = DEFAULT_MAX_EXPANSION_RATIO,
) -> IngestionResult:
    """Importa un Excel MTO, detecta cabecera y devuelve SourceRow ordenadas.

    Aplica límites de expansión de archivo/sharedStrings antes de abrir openpyxl,
    valida dimensiones declaradas, reinicia las dimensiones de la hoja para no
    perder filas cuando `<dimension>` está truncado y aplica límites estrictos
    de filas, columnas y celdas sobre el contenido real.
    """
    import zipfile
    from openpyxl.utils.exceptions import InvalidFileException

    raw_bytes: Optional[bytes] = None
    if isinstance(source, (str, Path)):
        src_path = Path(source)
        _validate_xlsx_archive(
            src_path,
            archive_size=src_path.stat().st_size,
            max_cells=max_cells,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_shared_strings_bytes=max_shared_strings_bytes,
            max_expansion_ratio=max_expansion_ratio,
        )
    elif isinstance(source, bytes):
        raw_bytes = source
        _validate_xlsx_archive(
            io.BytesIO(raw_bytes),
            archive_size=len(raw_bytes),
            max_cells=max_cells,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_shared_strings_bytes=max_shared_strings_bytes,
            max_expansion_ratio=max_expansion_ratio,
        )
    else:
        raw_bytes = source.read()
        _validate_xlsx_archive(
            io.BytesIO(raw_bytes),
            archive_size=len(raw_bytes),
            max_cells=max_cells,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_shared_strings_bytes=max_shared_strings_bytes,
            max_expansion_ratio=max_expansion_ratio,
        )

    wb = None
    wb_formulas = None
    try:
        try:
            if raw_bytes is None:
                wb = openpyxl.load_workbook(source, data_only=True, read_only=True)
                wb_formulas = openpyxl.load_workbook(source, data_only=False, read_only=True)
            else:
                wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
                wb_formulas = openpyxl.load_workbook(
                    io.BytesIO(raw_bytes), data_only=False, read_only=True
                )
        except (zipfile.BadZipFile, InvalidFileException, KeyError) as exc:
            raise IngestionError(f"El archivo no es un libro Excel (.xlsx) válido: {exc}") from exc

        if sheet_name is not None:
            if sheet_name not in wb.sheetnames:
                raise IngestionError(
                    f"La hoja '{sheet_name}' no existe. Hojas disponibles: {wb.sheetnames}"
                )
            ws = wb[sheet_name]
            ws_formulas = wb_formulas[sheet_name]
        else:
            # Preferir hoja llamada 'MTO' (insensible a mayúsculas); si no, la primera hoja
            mto_sheets = [s for s in wb.sheetnames if s.strip().upper() == "MTO"]
            target_title = mto_sheets[0] if mto_sheets else wb.sheetnames[0]
            ws = wb[target_title]
            ws_formulas = wb_formulas[target_title]

        _validate_worksheet_limits(ws, max_rows=max_rows, max_cols=max_cols, max_cells=max_cells)
        _validate_worksheet_limits(
            ws_formulas, max_rows=max_rows, max_cols=max_cols, max_cells=max_cells
        )

        # Reiniciar dimensiones declaradas tras validarlas: evita que un <dimension>
        # incorrecto o truncado recorte filas reales en modo read_only.
        ws.reset_dimensions()
        ws_formulas.reset_dimensions()

        best_row_num: Optional[int] = None
        best_mapping: dict[str, int] = {}
        best_raw_headers: list[str] = []
        partial_candidates: list[tuple[int, dict[str, int]]] = []

        # Iterar en streaming sobre el contenido real aplicando límites estrictos
        from itertools import zip_longest

        val_iter = ws.iter_rows(min_row=1, min_col=1, values_only=True)
        raw_iter = ws_formulas.iter_rows(min_row=1, min_col=1, values_only=True)

        all_rows: list[tuple[Any, ...]] = []
        total_cells_seen = 0
        for row_idx_1, (v_row, f_row) in enumerate(zip_longest(val_iter, raw_iter, fillvalue=()), start=1):
            if row_idx_1 > max_rows:
                raise IngestionError(
                    f"La hoja '{ws.title}' excede el límite máximo de filas permitido (> {max_rows:,})."
                )
            row_width = max(len(v_row), len(f_row))
            if row_width > max_cols:
                raise IngestionError(
                    f"La hoja '{ws.title}' excede el límite máximo de columnas permitido "
                    f"({row_width:,} > {max_cols:,})."
                )
            total_cells_seen += row_width
            if total_cells_seen > max_cells:
                raise IngestionError(
                    f"La hoja '{ws.title}' excede el límite máximo de celdas permitido "
                    f"(> {max_cells:,})."
                )
            merged = tuple(
                (v_row[c_idx] if c_idx < len(v_row) and v_row[c_idx] is not None else (f_row[c_idx] if c_idx < len(f_row) else None))
                for c_idx in range(row_width)
            )
            all_rows.append(merged)

        for idx, row_vals in enumerate(all_rows[:max_header_scan_rows], start=1):
            mapping = _match_header_row(row_vals)
            if mapping:
                partial_candidates.append((idx, mapping))
            has_essentials = all(col in mapping for col in ESSENTIAL_COLUMNS)
            if has_essentials and len(mapping) > len(best_mapping):
                best_row_num = idx
                best_mapping = mapping
                best_raw_headers = [_stringify_cell(v) for v in row_vals]

        if best_row_num is None:
            # Construir error accionable detallando columnas faltantes
            if partial_candidates:
                closest_row, closest_map = max(partial_candidates, key=lambda x: len(x[1]))
                missing = [c for c in ESSENTIAL_COLUMNS if c not in closest_map]
                raise IngestionError(
                    f"No se pudo detectar una cabecera completa en la hoja '{ws.title}'. "
                    f"Fila más cercana: fila {closest_row} con columnas reconocidas {sorted(closest_map.keys())}; "
                    f"faltan columnas esenciales: {missing}."
                )
            raise IngestionError(
                f"No se encontró ninguna fila de cabecera reconocible en las primeras "
                f"{max_header_scan_rows} filas de la hoja '{ws.title}'. "
                f"Columnas esenciales esperadas: {list(ESSENTIAL_COLUMNS)}."
            )

        warnings: list[str] = []
        for optional_col in ("ITEM", "MATERIAL", "MEDIDA"):
            if optional_col not in best_mapping:
                warnings.append(
                    f"Columna opcional '{optional_col}' no detectada en cabecera (fila {best_row_num})."
                )

        source_rows: list[SourceRow] = []
        empty_skipped = 0
        row_index = 0

        for excel_row_num in range(best_row_num + 1, len(all_rows) + 1):
            row_vals = all_rows[excel_row_num - 1]
            # Omitir únicamente filas totalmente vacías
            if all(v is None or (isinstance(v, str) and not v.strip()) for v in row_vals):
                empty_skipped += 1
                continue

            raw_cells: dict[str, Any] = {}
            total_cols_for_raw = max(len(row_vals), len(best_raw_headers))
            for col_idx in range(total_cols_for_raw):
                val = row_vals[col_idx] if col_idx < len(row_vals) else None
                header_label = (
                    best_raw_headers[col_idx]
                    if col_idx < len(best_raw_headers) and best_raw_headers[col_idx]
                    else f"COL_{col_idx + 1}"
                )
                raw_cells[header_label] = None if val is None else str(val)

            def _get_col(canonical: str) -> Any:
                cidx = best_mapping.get(canonical)
                if cidx is None or cidx >= len(row_vals):
                    return None
                return row_vals[cidx]

            item_val = _get_col("ITEM")
            item_str = _stringify_cell(item_val) or None
            desc_str = _stringify_cell(_get_col("DESCRIPCION"))
            mat_str = _stringify_cell(_get_col("MATERIAL"))
            med_str = _stringify_cell(_get_col("MEDIDA"))

            qty, qty_raw, qty_err = _parse_quantity(_get_col("CANT."))
            unit, unit_raw, unit_err = _parse_unit(_get_col("UD"))

            errors: list[str] = []
            if not desc_str and not mat_str and not med_str:
                errors.append("Fila sin texto descriptivo en DESCRIPCION, MATERIAL ni MEDIDA.")
            if qty_err:
                errors.append(qty_err)
            if unit_err:
                errors.append(unit_err)

            source_rows.append(
                SourceRow(
                    source_id=_make_source_id(ws.title, excel_row_num, row_index),
                    row_index=row_index,
                    sheet=ws.title,
                    row_number=excel_row_num,
                    item=item_str,
                    descripcion=desc_str,
                    material_col=mat_str,
                    medida_col=med_str,
                    raw_cells=raw_cells,
                    quantity=qty,
                    quantity_raw=qty_raw,
                    unit=unit,
                    unit_raw=unit_raw,
                    ingestion_errors=errors,
                )
            )
            row_index += 1

        return IngestionResult(
            sheet_name=ws.title,
            header_row_number=best_row_num,
            column_mapping=best_mapping,
            raw_headers=best_raw_headers,
            rows=source_rows,
            empty_rows_skipped=empty_skipped,
            warnings=warnings,
        )
    finally:
        if wb is not None:
            wb.close()
        if wb_formulas is not None:
            wb_formulas.close()
