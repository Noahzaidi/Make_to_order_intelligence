"""Parametrized unit tests covering all canonical catalog equivalence tables in config/rules.yaml."""

from __future__ import annotations

import pytest

from src.config_loader import load_rules
from src.normalization import (
    normalize_acabado,
    normalize_calidad,
    normalize_material,
    normalize_nombre,
    normalize_norma,
)

RULES = load_rules()

# --- Sección 3: Nombre ---
NOMBRE_CASES = [
    ("THREADED ROD", "VARILLA ROSCADA"),
    ("VARILLA ROSCADA", "VARILLA ROSCADA"),
    ("STUD", "ESPARRAGO"),
    ("ESPARRAGO", "ESPARRAGO"),
    ("Espárrago", "ESPARRAGO"),
    ("STUD BOLT", "ESPARRAGO"),
    ("SCREW", "TORNILLO"),
    ("BOLT", "TORNILLO"),
    ("TORNILLO", "TORNILLO"),
    ("Tornillo hexagonal", "TORNILLO"),
    ("Tornillo Allen cilindrico", "TORNILLO"),
    ("HEX BOLT", "TORNILLO"),
    ("NUT", "TUERCA"),
    ("TUERCA", "TUERCA"),
    ("HEX. NUT", "TUERCA"),
    ("Tuerca autoblocante", "TUERCA"),
    ("2 tuercas", "TUERCA"),
    ("WASHER", "ARANDELA"),
    ("ARANDELA", "ARANDELA"),
    ("Arandela plana", "ARANDELA"),
    ("2 arandelas", "ARANDELA"),
]


@pytest.mark.parametrize("raw,expected", NOMBRE_CASES)
def test_nombre_equivalences(raw: str, expected: str) -> None:
    val, _ = normalize_nombre(raw, RULES)
    assert val == expected


# --- Sección 4: Material ---
MATERIAL_CASES = [
    ("ACERO", "AC"),
    ("acero", "AC"),
    ("STEEL", "AC"),
    ("AC", "AC"),
    ("CARBON STEEL", "AC"),
    ("INOX", "INOX"),
    ("INOXIDABLE", "INOX"),
    ("ACERO INOXIDABLE", "INOX"),
    ("STAINLESS STEEL", "INOX"),
    ("LATON", "LATON"),
    ("BRASS", "BRASS"),
    ("TITANIO", "TITANIO"),
]


@pytest.mark.parametrize("raw,expected", MATERIAL_CASES)
def test_material_equivalences(raw: str, expected: str) -> None:
    val, _ = normalize_material(raw, RULES)
    assert val == expected


@pytest.mark.parametrize(
    "not_material",
    ["A4-70", "A4-80", "A2", "8.8", "12.9", "ASTM A193 GR B7", "ASTM A193 GR B7/A194 GR 2H", "DIN 934", "316"],
)
def test_material_rejects_grades_and_standards(not_material: str) -> None:
    val, note = normalize_material(not_material, RULES)
    assert val is None
    assert "rejected_quality_or_standard_as_material" in note


# --- Sección 5: Calidad (todos los grupos G1-G14) ---
CALIDAD_GROUP_CASES = [
    ("A2", "G1"),
    ("A2-70", "G1"),
    ("18-8", "G1"),
    ("304", "G1"),
    ("A2-80", "G2"),
    ("A4", "G3"),
    ("A4-70", "G3"),
    ("316", "G3"),
    ("A4-80", "G4"),
    ("8.8", "G5"),
    ("GRADE 5", "G5"),
    ("GRADO 5", "G5"),
    ("10.9", "G6"),
    ("GRADE 8", "G6"),
    ("GRADO 8", "G6"),
    ("12.9", "G7"),
    ("8", "G8"),
    ("10", "G9"),
    ("100HV", "G10"),
    ("140HV", "G11"),
    ("160HV", "G12"),
    ("200HV", "G13"),
    ("300HV", "G14"),
]


@pytest.mark.parametrize("raw,expected_group", CALIDAD_GROUP_CASES)
def test_calidad_groups_g1_to_g14(raw: str, expected_group: str) -> None:
    val, grp, _ = normalize_calidad(raw, RULES)
    assert val is not None
    assert grp == expected_group


def test_calidad_external_marked_and_doubtful_rejection() -> None:
    val_b7, grp_b7, _ = normalize_calidad("GR B7", RULES)
    assert val_b7 == "B7" and grp_b7 is None

    val_2h, grp_2h, _ = normalize_calidad("GR 2H", RULES)
    assert val_2h == "2H" and grp_2h is None

    val_c8, grp_c8, _ = normalize_calidad("calidad 8", RULES)
    assert val_c8 == "8" and grp_c8 == "G8"

    val_c10, grp_c10, _ = normalize_calidad("calidad 10", RULES)
    assert val_c10 == "10" and grp_c10 == "G9"

    # Aislado con contexto que lo marca como grado
    val_ctx, grp_ctx, _ = normalize_calidad("B7", RULES, source_context="ASTM A193, GR B7")
    assert val_ctx == "B7" and grp_ctx is None

    # Token dudoso sin marca de grado no se clasifica como calidad
    val_bad, grp_bad, _ = normalize_calidad("XYZ99", RULES, source_context="BOLT XYZ99")
    assert val_bad is None and grp_bad is None


# --- Sección 8: TODAS las 25 equivalencias DIN -> ISO / EN ---
NORMA_EQUIVALENCE_CASES = [
    ("DIN 84", "ISO 1207"),
    ("DIN 440", "ISO 7094"),
    ("DIN 603", "ISO 8677"),
    ("DIN 912", "ISO 4762"),
    ("DIN 913", "ISO 4026"),
    ("DIN 916", "ISO 4029"),
    ("DIN 931", "ISO 4014"),
    ("DIN931", "ISO 4014"),
    ("DIN 933", "ISO 4017"),
    ("DIN933", "ISO 4017"),
    ("DIN 934", "ISO 4032"),
    ("DIN934", "ISO 4032"),
    ("DIN 935", "ISO 7035"),
    ("DIN 936", "ISO 4035"),
    ("DIN 960", "ISO 8765"),
    ("DIN 961", "ISO 1665"),
    ("DIN 963", "ISO 2009"),
    ("DIN 965", "ISO 7046"),
    ("DIN 980", "ISO 7042"),
    ("DIN 982", "ISO 7040"),
    ("DIN 985", "ISO 10511"),
    ("DIN 6923", "EN 1661"),
    ("DIN 7981 C-H", "ISO 7049"),
    ("DIN 7982 C-H", "ISO 7050"),
    ("DIN 7985", "ISO 7045"),
    ("DIN 7991", "ISO 10642"),
    ("DIN 9021", "ISO 7093"),
    ("DIN 125", "ISO 7089"),
    ("DIN125", "ISO 7089"),
    ("DIN 125 A", "ISO 7089"),
]


@pytest.mark.parametrize("raw,expected", NORMA_EQUIVALENCE_CASES)
def test_norma_all_official_equivalences(raw: str, expected: str) -> None:
    val, _ = normalize_norma(raw, RULES)
    assert val == expected


@pytest.mark.parametrize(
    "preserved",
    ["DIN 975", "ASTM A193", "ASTM A194", "ASTM F436", "ISO 4017", "DIN EN 14399", "ASME B18.2.1", "MSS SP-44"],
)
def test_norma_unlisted_din_and_other_standards_preserved(preserved: str) -> None:
    val, _ = normalize_norma(preserved, RULES)
    assert val == preserved


# --- Sección 9: Todos los 7 acabados y alias ---
ACABADO_CASES = [
    ("GEOMET", "GEOMET"),
    ("geomet", "GEOMET"),
    ("DACROMET", "DACROMET"),
    ("GALVANIZADO EN CALIENTE", "GALVANIZADO EN CALIENTE"),
    ("HOT DIP GALVANIZED", "GALVANIZADO EN CALIENTE"),
    ("GALVA", "GALVANIZADO EN CALIENTE"),
    ("HDG", "GALVANIZADO EN CALIENTE"),
    ("CINCADO", "CINCADO"),
    ("ZINCADO", "CINCADO"),
    ("zincada", "CINCADO"),
    ("ZN", "CINCADO"),
    ("ZP", "CINCADO"),
    ("zinc plated", "CINCADO"),
    ("PAVONADO", "PAVONADO"),
    ("BL", "PAVONADO"),
    ("NEGRO", "PAVONADO"),
    ("FOSFATADO", "FOSFATADO"),
    ("PHOSPHATED", "FOSFATADO"),
    ("BICROMATADO", "BICROMATADO"),
    ("YZP", "BICROMATADO"),
    ("YELLOW ZINC PLATED", "BICROMATADO"),
]


@pytest.mark.parametrize("raw,expected", ACABADO_CASES)
def test_acabado_all_official_aliases(raw: str, expected: str) -> None:
    val, _ = normalize_acabado(raw, RULES)
    assert val == expected
