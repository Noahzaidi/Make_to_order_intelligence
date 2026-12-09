"""Verificación determinista de evidencia literal y composición de sets.

Comprueba que cada literal extraído existe realmente en la columna de origen
citada, calcula offsets cuando la coincidencia es única, detecta duplicidades
entre componentes hermanos y contrasta las menciones reconocibles de tipos de
tornillería en DESCRIPCION frente a los componentes extraídos por el LLM.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

from src.schemas import (
    ATTRIBUTE_NAMES,
    Evidence,
    EvidenceScope,
    RowExtractionResult,
    SourceRow,
)

# Orden más largo primero para evitar solapamientos (ej. STUD BOLT antes que STUD o BOLT)
_MENTION_PATTERNS: list[tuple[str, str]] = [
    (r"\bTHREADED\s+RODS?\b", "VARILLA ROSCADA"),
    (r"\bVARILLAS?\s+ROSCADAS?\b", "VARILLA ROSCADA"),
    (r"\bSTUD\s+BOLTS?\b", "ESPARRAGO"),
    (r"\bSTUDS?\b", "ESPARRAGO"),
    (r"\bESPARRAGOS?\b", "ESPARRAGO"),
    (r"\bTORNILLOS?\b", "TORNILLO"),
    (r"\bSCREWS?\b", "TORNILLO"),
    (r"\bBOLTS?\b", "TORNILLO"),
    (r"\bTUERCAS?\b", "TUERCA"),
    (r"\bNUTS?\b", "TUERCA"),
    (r"\bARANDELAS?\b", "ARANDELA"),
    (r"\bWASHERS?\b", "ARANDELA"),
]

_COMBINED_MENTION_RE = re.compile(
    "|".join(f"(?P<T{i}>{pat})" for i, (pat, _) in enumerate(_MENTION_PATTERNS))
)
_GROUP_TO_TYPE = {f"T{i}": canonical for i, (_, canonical) in enumerate(_MENTION_PATTERNS)}


def strip_accents_upper(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if not unicodedata.combining(ch)).upper()


def _normalize_ws_case(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip()).casefold()


def _get_column_text(row: SourceRow, column: str) -> str:
    if column == "DESCRIPCION":
        return row.descripcion or ""
    if column == "MATERIAL":
        return row.material_col or ""
    if column == "MEDIDA":
        return row.medida_col or ""
    if column == "CANT.":
        return row.quantity_raw or ""
    if column == "UD":
        return row.unit_raw or ""
    return ""


def _find_all_occurrences(haystack: str, needle: str) -> list[tuple[int, int]]:
    """Busca coincidencias exactas o normalizadas por espacios y mayúsculas/minúsculas."""
    if not needle or not needle.strip() or not haystack:
        return []

    # 1. Coincidencia case-insensitive directa
    escaped = re.escape(needle.strip())
    matches = [(m.start(), m.end()) for m in re.finditer(escaped, haystack, flags=re.IGNORECASE)]
    if matches:
        return matches

    # 2. Normalización documentada de espacios internos (múltiples espacios -> \s+)
    tokens = needle.strip().split()
    if len(tokens) > 1:
        ws_pattern = r"\s+".join(re.escape(tok) for tok in tokens)
        matches = [
            (m.start(), m.end()) for m in re.finditer(ws_pattern, haystack, flags=re.IGNORECASE)
        ]
        if matches:
            return matches

    # 3. Fallback sin tildes + espacios colapsados (solo verificación booleana)
    if _normalize_ws_case(strip_accents_upper(needle)) in _normalize_ws_case(
        strip_accents_upper(haystack)
    ):
        return [(-1, -1)]
    return []


def detect_component_type_mentions(text: str) -> list[str]:
    """Detecta menciones de tipos de tornillería en un texto, ordenadas por aparición."""
    if not text:
        return []
    clean = strip_accents_upper(text)
    found: list[str] = []
    for match in _COMBINED_MENTION_RE.finditer(clean):
        group_name = match.lastgroup
        if group_name and group_name in _GROUP_TO_TYPE:
            found.append(_GROUP_TO_TYPE[group_name])
    return found


def verify_single_evidence(row: SourceRow, ev: Evidence) -> Evidence:
    """Verifica una única evidencia contra su columna original y rellena offsets si es única."""
    col_text = _get_column_text(row, ev.column)
    if not ev.literal or not ev.literal.strip():
        ev.verified = False
        ev.verification_note = "empty_literal"
        return ev

    matches = _find_all_occurrences(col_text, ev.literal)
    if not matches:
        ev.verified = False
        ev.verification_note = f"literal_not_found_in_{ev.column}"
        return ev

    ev.verified = True
    if ev.start_offset is not None and ev.end_offset is not None:
        # Verificar offsets proporcionados si existen
        if (
            0 <= ev.start_offset < ev.end_offset <= len(col_text)
            and _normalize_ws_case(col_text[ev.start_offset : ev.end_offset])
            == _normalize_ws_case(ev.literal)
        ):
            ev.verification_note = "offsets_verified"
        else:
            ev.verified = False
            ev.verification_note = "provided_offsets_mismatch"
        return ev

    if len(matches) == 1:
        start, end = matches[0]
        if start >= 0:
            ev.start_offset = start
            ev.end_offset = end
            ev.verification_note = "exact_unique_match"
        else:
            ev.verification_note = "verified_accent_ws_normalized"
    else:
        ev.verification_note = f"multiple_occurrences({len(matches)})"
    return ev


def verify_row_extraction(
    row: SourceRow,
    extraction: RowExtractionResult,
    rules: dict[str, Any] | None = None,
) -> RowExtractionResult:
    """Ejecuta todas las comprobaciones de evidencia literal y composición sobre una fila."""
    if extraction.failed:
        return extraction

    # 1. Verificar evidencias a nivel de fila
    for attr in ATTRIBUTE_NAMES:
        for ev in extraction.row_level_attributes.get(attr, []):
            verify_single_evidence(row, ev)

    # 2. Verificar cada componente y sus evidencias
    # Rastrear uso duplicado de la misma ubicación literal entre componentes hermanos
    claimed_locations: dict[tuple[str, str, int, int], list[str]] = {}
    claimed_multiplicity_locs: dict[tuple[str, int, int], list[str]] = {}

    for comp in extraction.components:
        span_matches = _find_all_occurrences(row.descripcion, comp.component_span)
        if span_matches:
            comp.span_verified = True
            comp.span_column = "DESCRIPCION"
        else:
            # Comprobar también MATERIAL / MEDIDA por si la descripción estuviera vacía
            alt_mat = _find_all_occurrences(row.material_col, comp.component_span)
            alt_med = _find_all_occurrences(row.medida_col, comp.component_span)
            if alt_mat:
                comp.span_verified = True
                comp.span_column = "MATERIAL"
            elif alt_med:
                comp.span_verified = True
                comp.span_column = "MEDIDA"
            else:
                comp.span_verified = False
                if "span_not_found" not in comp.ambiguity_codes:
                    comp.ambiguity_codes.append("span_not_found")

        if comp.multiplicity_evidence is not None:
            verify_single_evidence(row, comp.multiplicity_evidence)
            me = comp.multiplicity_evidence
            if me.verified and me.start_offset is not None and me.end_offset is not None:
                mkey = (me.column, me.start_offset, me.end_offset)
                claimed_multiplicity_locs.setdefault(mkey, []).append(comp.component_id)

        for attr in ATTRIBUTE_NAMES:
            for ev in comp.attributes.get(attr, []):
                ev.component_ref = comp.component_id
                verify_single_evidence(row, ev)
                if (
                    ev.verified
                    and ev.scope == EvidenceScope.COMPONENT
                    and ev.start_offset is not None
                    and ev.end_offset is not None
                    and attr in {"calidad", "norma", "acabado", "material"}
                ):
                    loc_key = (attr, ev.column, ev.start_offset, ev.end_offset)
                    claimed_locations.setdefault(loc_key, []).append(comp.component_id)

    # 3. Detectar duplicidades de la misma evidencia literal reclamada en ámbito 'component'
    # por más de un componente hermano (p. ej. '8.8' o 'zincado' global mal etiquetado).
    if len(extraction.components) > 1:
        duplicate_locs = {k for k, comp_ids in claimed_locations.items() if len(set(comp_ids)) > 1}
        if duplicate_locs:
            for comp in extraction.components:
                for attr in ("calidad", "norma", "acabado", "material"):
                    for ev in comp.attributes.get(attr, []):
                        if ev.start_offset is not None and ev.end_offset is not None:
                            loc_key = (attr, ev.column, ev.start_offset, ev.end_offset)
                            if loc_key in duplicate_locs:
                                ev.scope = EvidenceScope.AMBIGUOUS
                                ev.verification_note = (
                                    f"{ev.verification_note or 'verified'};"
                                    "duplicated_across_sibling_components"
                                )
        dup_mult_locs = {
            k for k, comp_ids in claimed_multiplicity_locs.items() if len(set(comp_ids)) > 1
        }
        if dup_mult_locs:
            for comp in extraction.components:
                me = comp.multiplicity_evidence
                if me is not None and me.start_offset is not None and me.end_offset is not None:
                    if (me.column, me.start_offset, me.end_offset) in dup_mult_locs:
                        me.verified = False
                        me.verification_note = "duplicated_multiplicity_across_sibling_components"

    # 4. Contrastar menciones reconocibles de tipos en DESCRIPCION vs componentes extraídos
    expected_mentions = detect_component_type_mentions(row.descripcion)
    extracted_types: list[str] = []
    for comp in extraction.components:
        # Detectar tipo desde evidencias de nombre o desde component_span
        nombre_texts = [ev.literal for ev in comp.attributes.get("nombre", []) if ev.verified]
        detected_for_comp: list[str] = []
        for txt in nombre_texts:
            detected_for_comp.extend(detect_component_type_mentions(txt))
        if not detected_for_comp and comp.span_verified:
            detected_for_comp.extend(detect_component_type_mentions(comp.component_span))
        if detected_for_comp:
            extracted_types.append(detected_for_comp[0])
        else:
            extracted_types.append("UNKNOWN")

    if len(extraction.components) == 0:
        extraction.composition_uncertain = True
        if expected_mentions:
            extraction.composition_notes.append(
                f"El extractor devolvió 0 componentes pero DESCRIPCION menciona: {expected_mentions}."
            )
        else:
            extraction.composition_notes.append(
                "No se identificó ningún componente de tornillería en la fila."
            )
    elif expected_mentions:
        if Counter(expected_mentions) != Counter(extracted_types):
            extraction.composition_uncertain = True
            extraction.composition_notes.append(
                "Discrepancia entre tipos mencionados en DESCRIPCION "
                f"({expected_mentions}) y componentes extraídos ({extracted_types})."
            )

    if any(comp.span_verified is False for comp in extraction.components):
        extraction.composition_uncertain = True
        extraction.composition_notes.append(
            "Al menos un componente extraído carece de fragmento literal verificable en origen."
        )

    return extraction
