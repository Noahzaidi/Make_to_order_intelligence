"""Unit tests for deterministic evidence verification, normalization, and Policy Gate.

Note: these tests feed structured mock extractions directly into the deterministic
engine (evidence verifier -> normalizer -> Policy Gate). They verify deterministic
invariants and are not live LLM accuracy measurements.
"""

from __future__ import annotations

from src.config_loader import load_policy, load_rules
from src.evidence import verify_row_extraction
from src.extraction import adapt_llm_extraction
from src.normalization import normalize_row_components
from src.schemas import (
    ComponentStatus,
    LLMEvidenceItem,
    LLMRawAttributes,
    LLMRawComponent,
    LLMRowExtraction,
    ReviewReasonCode,
    SourceRow,
)
from src.validation import evaluate_policy_gate, update_set_readiness

RULES = load_rules()
POLICY = load_policy()


def _run_deterministic(row: SourceRow, llm_out: LLMRowExtraction):
    ext = adapt_llm_extraction(row, llm_out)
    verify_row_extraction(row, ext, RULES)
    comps = normalize_row_components(row, ext, RULES, POLICY)
    for c in comps:
        evaluate_policy_gate(c, RULES, POLICY)
    update_set_readiness(comps, [])
    return ext, comps


def _ev(col: str, lit: str, scope: str = "component") -> LLMEvidenceItem:
    return LLMEvidenceItem(column=col, literal=lit, scope=scope)  # type: ignore[arg-type]


def test_stud_bolt_set_multiplicity_astm_grades_and_unitless_inch_length() -> None:
    row = SourceRow(
        source_id="SYN_SET_01",
        row_index=0,
        sheet="MTO",
        row_number=5,
        item="B-101",
        descripcion='STUD BOLT 5/8" X 140 LG, ASTM A193, GR B7 W/2 HEX. NUT 5/8", ASTM A194, GR 2H, 2 WASHER 5/8", ASTM F436',
        material_col="ASTM A193 GR B7/A194 GR 2H",
        medida_col='5/8" X 140',
        quantity=30.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span='STUD BOLT 5/8" X 140 LG, ASTM A193, GR B7',
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "STUD BOLT")],
                    medida=[_ev("DESCRIPCION", '5/8" X 140 LG')],
                    longitud=[_ev("DESCRIPCION", "140 LG")],
                    norma=[_ev("DESCRIPCION", "ASTM A193")],
                    calidad=[_ev("DESCRIPCION", "GR B7")],
                ),
            ),
            LLMRawComponent(
                component_span='W/2 HEX. NUT 5/8", ASTM A194, GR 2H',
                role="secondary",
                multiplicity_literal="W/2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "HEX. NUT")],
                    medida=[_ev("DESCRIPCION", '5/8"')],
                    norma=[_ev("DESCRIPCION", "ASTM A194")],
                    calidad=[_ev("DESCRIPCION", "GR 2H")],
                ),
            ),
            LLMRawComponent(
                component_span='2 WASHER 5/8", ASTM F436',
                role="secondary",
                multiplicity_literal="2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "WASHER")],
                    medida=[_ev("DESCRIPCION", '5/8"')],
                    norma=[_ev("DESCRIPCION", "ASTM F436")],
                ),
            ),
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    assert len(comps) == 3
    assert [c.nombre for c in comps] == ["ESPARRAGO", "TUERCA", "ARANDELA"]
    assert [c.cantidad_final for c in comps] == [30.0, 60.0, 60.0]
    assert comps[0].calidad == "B7" and comps[0].longitud == "140" and comps[0].unidad_longitud is None
    assert comps[1].calidad == "2H" and comps[1].longitud == "N/A"
    assert comps[2].calidad is None and comps[2].longitud == "N/A"
    assert any(
        r.code == ReviewReasonCode.MISSING_SOURCE_DATA and r.attribute == "calidad"
        for r in comps[2].review_reasons
    )
    assert any(
        r.code == ReviewReasonCode.POLICY_UNDEFINED and r.attribute == "longitud"
        for r in comps[0].review_reasons
    )


def test_distinct_local_grades_not_overwritten_by_global_material_cell() -> None:
    row = SourceRow(
        source_id="SYN_SET_02",
        row_index=1,
        sheet="MTO",
        row_number=6,
        item="B-102",
        descripcion="BOLT DIN931 M14x70 A4-70 with NUT DIN934 M14 A4-80",
        material_col="A4-70",
        medida_col="M14x70",
        quantity=45.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="BOLT DIN931 M14x70 A4-70",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "BOLT")],
                    norma=[_ev("DESCRIPCION", "DIN931")],
                    medida=[_ev("DESCRIPCION", "M14x70")],
                    calidad=[_ev("DESCRIPCION", "A4-70")],
                ),
            ),
            LLMRawComponent(
                component_span="NUT DIN934 M14 A4-80",
                role="secondary",
                multiplicity_literal=None,
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "NUT")],
                    norma=[_ev("DESCRIPCION", "DIN934")],
                    medida=[_ev("DESCRIPCION", "M14")],
                    calidad=[_ev("DESCRIPCION", "A4-80")],
                ),
            ),
        ],
        row_level_attributes=LLMRawAttributes(
            calidad=[_ev("MATERIAL", "A4-70", scope="row")],
        ),
    )
    _, comps = _run_deterministic(row, llm_out)
    assert comps[0].grupo_calidad == "G3" and comps[0].norma == "ISO 4014" and comps[0].cantidad_final == 45.0
    assert comps[1].grupo_calidad == "G4" and comps[1].norma == "ISO 4032" and comps[1].cantidad_final is None
    assert any(
        r.code == ReviewReasonCode.POLICY_UNDEFINED and r.attribute == "cantidad_final"
        for r in comps[1].review_reasons
    )


def test_din975_preserved_single_source_measure_extrapolated_and_ambiguous_scope_blocked() -> None:
    row = SourceRow(
        source_id="SYN_SET_03",
        row_index=2,
        sheet="MTO",
        row_number=7,
        item="B-103",
        descripcion="Conjunto esparrago M24 x 220 DIN 975 con 2 tuercas DIN 934 y 2 arandelas DIN 125, 8.8, zincado",
        material_col="8.8",
        medida_col="M24x220",
        quantity=25.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="esparrago M24 x 220 DIN 975",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "esparrago")],
                    medida=[_ev("DESCRIPCION", "M24 x 220")],
                    norma=[_ev("DESCRIPCION", "DIN 975")],
                ),
            ),
            LLMRawComponent(
                component_span="2 tuercas DIN 934",
                role="secondary",
                multiplicity_literal="2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "tuercas")],
                    norma=[_ev("DESCRIPCION", "DIN 934")],
                ),
            ),
            LLMRawComponent(
                component_span="2 arandelas DIN 125",
                role="secondary",
                multiplicity_literal="2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "arandelas")],
                    norma=[_ev("DESCRIPCION", "DIN 125")],
                ),
            ),
        ],
        row_level_attributes=LLMRawAttributes(
            calidad=[_ev("DESCRIPCION", "8.8", scope="ambiguous"), _ev("MATERIAL", "8.8", scope="row")],
            acabado=[_ev("DESCRIPCION", "zincado", scope="ambiguous")],
        ),
    )
    _, comps = _run_deterministic(row, llm_out)
    assert [c.cantidad_final for c in comps] == [25.0, 50.0, 50.0]
    assert [c.norma for c in comps] == ["DIN 975", "ISO 4032", "ISO 7089"]
    assert [c.medida for c in comps] == ["M24", "M24", "M24"]
    for c in comps:
        assert c.calidad is None
        assert c.acabado is None
        assert any(r.code == ReviewReasonCode.AMBIGUOUS_SCOPE and r.attribute == "calidad" for r in c.review_reasons)
        assert any(r.code == ReviewReasonCode.AMBIGUOUS_SCOPE and r.attribute == "acabado" for r in c.review_reasons)


def test_single_stud_bolt_produces_one_component_only() -> None:
    row = SourceRow(
        source_id="SYN_SGL_01",
        row_index=3,
        sheet="MTO",
        row_number=8,
        item="B-104",
        descripcion='STUD BOLT 5/8" X 120 LG, ASTM A193, GR B7',
        material_col="ASTM A193 GR B7",
        medida_col='5/8" X 120',
        quantity=35.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span='STUD BOLT 5/8" X 120 LG, ASTM A193, GR B7',
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "STUD BOLT")],
                    medida=[_ev("DESCRIPCION", '5/8" X 120 LG')],
                    norma=[_ev("DESCRIPCION", "ASTM A193")],
                    calidad=[_ev("DESCRIPCION", "GR B7")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    assert len(comps) == 1
    assert comps[0].nombre == "ESPARRAGO" and comps[0].medida == '5/8"' and comps[0].longitud == "120"
    assert comps[0].unidad_longitud is None
    assert comps[0].status == ComponentStatus.REVISION_MANUAL


def test_nut_with_bolt_strength_class_flagged_by_coherence_policy() -> None:
    row = SourceRow(
        source_id="SYN_SGL_02",
        row_index=4,
        sheet="MTO",
        row_number=9,
        item="B-105",
        descripcion="Tuerca autoblocante DIN 985 M14, 8.8, zincada",
        material_col="8.8",
        medida_col="M14",
        quantity=220.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tuerca autoblocante DIN 985 M14, 8.8, zincada",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tuerca autoblocante")],
                    norma=[_ev("DESCRIPCION", "DIN 985")],
                    medida=[_ev("DESCRIPCION", "M14")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zincada")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    c = comps[0]
    assert c.norma == "ISO 10511" and c.longitud == "N/A" and c.acabado == "CINCADO"
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert any(r.policy_id == "coherencia_tuerca_calidad_tornillo" for r in c.review_reasons)


def test_explicit_steel_washer_without_grade_blocked_by_hard_rule() -> None:
    row = SourceRow(
        source_id="SYN_SGL_03",
        row_index=5,
        sheet="MTO",
        row_number=10,
        item="B-106",
        descripcion="Arandela plana DIN 125 M12, acero, zincada",
        material_col="acero",
        medida_col="M12",
        quantity=190.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Arandela plana DIN 125 M12, acero, zincada",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Arandela plana")],
                    norma=[_ev("DESCRIPCION", "DIN 125")],
                    medida=[_ev("DESCRIPCION", "M12")],
                    material=[_ev("DESCRIPCION", "acero")],
                    acabado=[_ev("DESCRIPCION", "zincada")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    c = comps[0]
    assert c.material == "AC" and c.norma == "ISO 7089" and c.acabado == "CINCADO"
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.MISSING_SOURCE_DATA and r.attribute == "calidad"
        for r in c.review_reasons
    )


def test_complete_bolt_auto_resolved_with_valid_empty_finish() -> None:
    row = SourceRow(
        source_id="SYN_OK_01",
        row_index=0,
        sheet="MTO",
        row_number=4,
        item="SINTETICO-01",
        descripcion="Tornillo hexagonal acero inoxidable DIN 931 M12 x 50 mm, A4-70",
        material_col="acero inoxidable",
        medida_col="M12x50",
        quantity=80.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero inoxidable DIN 931 M12 x 50 mm, A4-70",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero inoxidable")],
                    norma=[_ev("DESCRIPCION", "DIN 931")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "A4-70")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    c = comps[0]
    assert c.status == ComponentStatus.RESUELTA
    assert c.set_ready is True
    assert c.material == "INOX"
    assert c.acabado == ""
    assert c.norma == "ISO 4014"
    assert c.longitud == "50" and c.unidad_longitud == "mm"
    assert c.cantidad_final == 80.0


def test_hallucinated_evidence_blocked_for_review() -> None:
    row = SourceRow(
        source_id="SYN_HALLU",
        row_index=0,
        sheet="MTO",
        row_number=5,
        item="H1",
        descripcion="Tornillo DIN 933 M10 x 40 mm, 8.8",
        material_col="8.8",
        medida_col="M10x40",
        quantity=10.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo DIN 933 M10 x 40 mm, 8.8",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],  # Hallucinated literal not present in DESCRIPCION
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M10 x 40 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    c = comps[0]
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert c.material is None
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "material"
        for r in c.review_reasons
    )


def test_conflicting_measures_and_multiple_measure_sources_no_extrapolation() -> None:
    row = SourceRow(
        source_id="SYN_MED_01",
        row_index=0,
        sheet="MTO",
        row_number=6,
        item="M-10A",
        descripcion="BOLT M16x60 DIN 933 with 1 NUT M16 DIN 934 and 1 WASHER DIN 125",
        material_col="8.8",
        medida_col="M16x60",
        quantity=20.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="BOLT M16x60 DIN 933",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "BOLT")],
                    medida=[_ev("DESCRIPCION", "M16x60")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                ),
            ),
            LLMRawComponent(
                component_span="1 NUT M16 DIN 934",
                role="secondary",
                multiplicity_literal="1",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "NUT")],
                    medida=[_ev("DESCRIPCION", "M16")],
                    norma=[_ev("DESCRIPCION", "DIN 934")],
                ),
            ),
            LLMRawComponent(
                component_span="1 WASHER DIN 125",
                role="secondary",
                multiplicity_literal="1",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "WASHER")],
                    norma=[_ev("DESCRIPCION", "DIN 125")],
                ),
            ),
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    assert comps[2].medida is None
    assert any(
        r.code == ReviewReasonCode.POLICY_UNDEFINED and r.attribute == "medida"
        for r in comps[2].review_reasons
    )

    row_conflict = SourceRow(
        source_id="SYN_MED_02",
        row_index=1,
        sheet="MTO",
        row_number=7,
        item="M-10B",
        descripcion="Tornillo acero DIN 933 M12 x 40 mm 8.8",
        material_col="acero",
        medida_col="M16x40",
        quantity=10.0,
        unit="uds",
    )
    llm_conflict = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo acero DIN 933 M12 x 40 mm 8.8",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[
                        _ev("DESCRIPCION", "M12 x 40 mm"),
                        _ev("MEDIDA", "M16x40", scope="row"),
                    ],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_b = _run_deterministic(row_conflict, llm_conflict)
    assert comps_b[0].medida is None
    assert comps_b[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.CONFLICTING_EVIDENCE and r.attribute == "medida"
        for r in comps_b[0].review_reasons
    )


def test_duplicate_multiplicity_claimed_by_sibling_components_blocked() -> None:
    row = SourceRow(
        source_id="DUP_MULT",
        row_index=0,
        sheet="MTO",
        row_number=5,
        item="DM1",
        descripcion='STUD BOLT steel 7/8" X 5" ASTM A193 GR B7 W/2 HEX. NUT steel 7/8" ASTM A194 GR 2H',
        material_col="steel",
        medida_col='7/8" X 5"',
        quantity=40.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span='STUD BOLT steel 7/8" X 5" ASTM A193 GR B7',
                role="primary",
                multiplicity_literal="W/2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "STUD BOLT")],
                    material=[_ev("DESCRIPCION", "steel")],
                    medida=[_ev("DESCRIPCION", '7/8" X 5"')],
                    norma=[_ev("DESCRIPCION", "ASTM A193")],
                    calidad=[_ev("DESCRIPCION", "GR B7")],
                ),
            ),
            LLMRawComponent(
                component_span='HEX. NUT steel 7/8" ASTM A194 GR 2H',
                role="secondary",
                multiplicity_literal="W/2",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "HEX. NUT")],
                    material=[_ev("DESCRIPCION", "steel")],
                    medida=[_ev("DESCRIPCION", '7/8"')],
                    norma=[_ev("DESCRIPCION", "ASTM A194")],
                    calidad=[_ev("DESCRIPCION", "GR 2H")],
                ),
            ),
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    for c in comps:
        assert c.cantidad_final is None
        assert c.status == ComponentStatus.REVISION_MANUAL
        assert any(
            r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "cantidad_final"
            for r in c.review_reasons
        )


def test_dimension_digits_cannot_become_multiplicity_multiplier() -> None:
    from src.normalization import parse_multiplicity_literal

    # Parser rejects embedded dimension/standard/grade/unit strings
    for bad in ("M20", "DIN 934", "8.8", "20 mm", "2H", "0", "M20x80"):
        val, _ = parse_multiplicity_literal(bad)
        assert val is None, f"Esperado rechazo de multiplicidad para '{bad}'"
    for good, expected in (("2", 2.0), ("W/2", 2.0), ("C/W 2", 2.0), ("dos", 2.0), ("2 tuercas", 2.0)):
        val, _ = parse_multiplicity_literal(good)
        assert val == expected

    # End-to-end: bolt containing M20 must NEVER accept '20' as multiplicity (10 -> 200)
    row = SourceRow(
        source_id="MULT_M20",
        row_index=0,
        sheet="MTO",
        row_number=12,
        item="M20-1",
        descripcion="Tornillo hexagonal acero DIN 933 M20x80 mm, 8.8",
        material_col="acero",
        medida_col="M20x80",
        quantity=10.0,
        unit="uds",
    )
    llm_out = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M20x80 mm, 8.8",
                role="primary",
                multiplicity_literal="20",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M20x80 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_out)
    assert comps[0].cantidad_final is None
    assert comps[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "cantidad_final"
        for r in comps[0].review_reasons
    )

    # Also reject standard number immediately before component noun ('DIN 934 tuerca')
    row_std = SourceRow(
        source_id="MULT_DIN934",
        row_index=1,
        sheet="MTO",
        row_number=13,
        item="M20-2",
        descripcion="DIN 934 tuerca acero M12, calidad 8",
        material_col="acero",
        medida_col="M12",
        quantity=10.0,
        unit="uds",
    )
    llm_std = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="DIN 934 tuerca acero M12, calidad 8",
                role="primary",
                multiplicity_literal="934",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "tuerca")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 934")],
                    medida=[_ev("DESCRIPCION", "M12")],
                    calidad=[_ev("DESCRIPCION", "calidad 8")],
                ),
            )
        ]
    )
    _, comps_std = _run_deterministic(row_std, llm_std)
    assert comps_std[0].cantidad_final is None
    assert comps_std[0].status == ComponentStatus.REVISION_MANUAL


def test_dimension_parsing_preserves_units_and_rejects_partial_or_unsupported_formats() -> None:
    from src.normalization import parse_longitud_literal, parse_medida_literal

    # M12 x 2" must keep inch unit, never turn into 2 mm
    assert parse_medida_literal('M12 x 2"') == ("M12", "2", '"', "metric_mxl")
    # Thread-pitch triple-segment and unsupported units must be rejected (never truncated)
    assert parse_medida_literal("M12x1.75x60 mm")[0] is None
    assert parse_medida_literal("M12x50 cm")[0] is None
    assert parse_longitud_literal("M12x1.75x60 mm")[0] is None
    assert parse_longitud_literal("50 cm")[0] is None

    # End-to-end 1: M12 x 2" keeps unit '"' (never 'mm')
    row_in = SourceRow(
        source_id="DIM_IN",
        row_index=0,
        sheet="MTO",
        row_number=20,
        item="D1",
        descripcion='Tornillo acero DIN 933 M12 x 2", 8.8',
        material_col="acero",
        medida_col="",
        quantity=15.0,
        unit="uds",
    )
    llm_in = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span='Tornillo acero DIN 933 M12 x 2", 8.8',
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", 'M12 x 2"')],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_in = _run_deterministic(row_in, llm_in)
    assert comps_in[0].medida == "M12"
    assert comps_in[0].longitud == "2"
    assert comps_in[0].unidad_longitud == '"'

    # End-to-end 2: if LLM drops '"' and returns 'M12 x 2', must NOT assume mm from M12 x 2" in source
    llm_trunc = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span='Tornillo acero DIN 933 M12 x 2", 8.8',
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 2")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_trunc = _run_deterministic(row_in, llm_trunc)
    assert comps_trunc[0].unidad_longitud is None
    assert comps_trunc[0].status == ComponentStatus.REVISION_MANUAL

    # End-to-end 3: M12x1.75x60 mm must NOT silently become 1 mm / RESUELTA
    row_pitch = SourceRow(
        source_id="DIM_PITCH",
        row_index=1,
        sheet="MTO",
        row_number=21,
        item="D2",
        descripcion="Tornillo acero DIN 933 M12x1.75x60 mm, 8.8",
        material_col="acero",
        medida_col="M12x1.75x60 mm",
        quantity=15.0,
        unit="uds",
    )
    llm_pitch = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo acero DIN 933 M12x1.75x60 mm, 8.8",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12x1.75x60 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_pitch = _run_deterministic(row_pitch, llm_pitch)
    assert comps_pitch[0].medida is None
    assert comps_pitch[0].longitud is None
    assert comps_pitch[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "medida"
        for r in comps_pitch[0].review_reasons
    )


def test_omitted_coating_in_source_blocks_approval_instead_of_approving_uncoated() -> None:
    # 1. Explicit finish 'zincado' in DESCRIPCION omitted by extractor -> must block
    row = SourceRow(
        source_id="FIN_OMIT_1",
        row_index=0,
        sheet="MTO",
        row_number=30,
        item="F1",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado",
        material_col="acero",
        medida_col="M12x50",
        quantity=50.0,
        unit="uds",
    )
    llm_omit = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[],  # Omitted!
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_omit)
    c = comps[0]
    assert c.acabado is None
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "acabado"
        for r in c.review_reasons
    )
    acabado_trace = next(t for t in c.trace if t.attribute == "acabado")
    assert acabado_trace.evidence_verified is False

    # 2. Unlisted coating 'PTFE' omitted by extractor -> also blocked
    row_ptfe = SourceRow(
        source_id="FIN_OMIT_2",
        row_index=1,
        sheet="MTO",
        row_number=31,
        item="F2",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, PTFE",
        material_col="acero",
        medida_col="M12x50",
        quantity=50.0,
        unit="uds",
    )
    llm_ptfe = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, PTFE",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_ptfe = _run_deterministic(row_ptfe, llm_ptfe)
    assert comps_ptfe[0].acabado is None
    assert comps_ptfe[0].status == ComponentStatus.REVISION_MANUAL

    # 3. 2-component set where bolt claims 'zincado' and washer genuinely has no coating -> washer keeps ''
    row_set = SourceRow(
        source_id="FIN_SET_MIX",
        row_index=2,
        sheet="MTO",
        row_number=32,
        item="F3",
        descripcion="Tornillo acero DIN 933 M12 x 50 mm 8.8 zincado + 1 arandela inox DIN 125 M12 A4-70",
        material_col="",
        medida_col="",
        quantity=20.0,
        unit="uds",
    )
    llm_set = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo acero DIN 933 M12 x 50 mm 8.8 zincado",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zincado")],
                ),
            ),
            LLMRawComponent(
                component_span="1 arandela inox DIN 125 M12 A4-70",
                role="secondary",
                multiplicity_literal="1",
                multiplicity_column="DESCRIPCION",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "arandela")],
                    material=[_ev("DESCRIPCION", "inox")],
                    norma=[_ev("DESCRIPCION", "DIN 125")],
                    medida=[_ev("DESCRIPCION", "M12")],
                    calidad=[_ev("DESCRIPCION", "A4-70")],
                ),
            ),
        ]
    )
    _, comps_set = _run_deterministic(row_set, llm_set)
    assert comps_set[0].acabado == "CINCADO" and comps_set[0].status == ComponentStatus.RESUELTA
    assert comps_set[1].acabado == "" and comps_set[1].status == ComponentStatus.RESUELTA


def test_conflicting_embedded_lengths_trigger_conflict_and_block_approval() -> None:
    row = SourceRow(
        source_id="LEN_CONF_1",
        row_index=0,
        sheet="MTO",
        row_number=40,
        item="L1",
        descripcion="Tornillo acero DIN 933 M12x50 mm, 8.8",
        material_col="acero",
        medida_col="M12x60 mm",
        quantity=25.0,
        unit="uds",
    )
    llm_conf = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo acero DIN 933 M12x50 mm, 8.8",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[
                        _ev("DESCRIPCION", "M12x50 mm"),
                        _ev("MEDIDA", "M12x60 mm", scope="row"),
                    ],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_conf)
    assert comps[0].medida == "M12"
    assert comps[0].longitud is None
    assert comps[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.CONFLICTING_EVIDENCE and r.attribute == "longitud"
        for r in comps[0].review_reasons
    )

    # Also test conflicting embedded length units (50 mm vs 50")
    row_unit_conf = SourceRow(
        source_id="LEN_CONF_2",
        row_index=1,
        sheet="MTO",
        row_number=41,
        item="L2",
        descripcion="Tornillo acero DIN 933 M12x50 mm, 8.8",
        material_col="acero",
        medida_col='M12x50"',
        quantity=25.0,
        unit="uds",
    )
    llm_unit_conf = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo acero DIN 933 M12x50 mm, 8.8",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[
                        _ev("DESCRIPCION", "M12x50 mm"),
                        _ev("MEDIDA", 'M12x50"', scope="row"),
                    ],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                ),
            )
        ]
    )
    _, comps_u = _run_deterministic(row_unit_conf, llm_unit_conf)
    assert comps_u[0].longitud is None
    assert comps_u[0].unidad_longitud is None
    assert comps_u[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.CONFLICTING_EVIDENCE and r.attribute == "longitud"
        for r in comps_u[0].review_reasons
    )


def test_partial_coating_extraction_blocks_incomplete_specification() -> None:
    # 1. Source has 'zincado PTFE', extractor extracts only 'zincado' -> MUST block, never RESUELTA as CINCADO
    row = SourceRow(
        source_id="FIN_PARTIAL_1",
        row_index=0,
        sheet="MTO",
        row_number=50,
        item="FP1",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado PTFE",
        material_col="acero",
        medida_col="M12x50",
        quantity=30.0,
        unit="uds",
    )
    llm_partial = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado PTFE",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zincado")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_partial)
    c = comps[0]
    assert c.acabado is None
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "acabado"
        for r in c.review_reasons
    )
    acabado_trace = next(t for t in c.trace if t.attribute == "acabado")
    assert acabado_trace.evidence_verified is False

    # 2. If extractor bundles compound 'zincado PTFE' as one literal -> also rejected (not silently mapped to CINCADO)
    llm_bundled = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado PTFE",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zincado PTFE")],
                ),
            )
        ]
    )
    _, comps_b = _run_deterministic(row, llm_bundled)
    assert comps_b[0].acabado is None
    assert comps_b[0].status == ComponentStatus.REVISION_MANUAL

    # 3. Same canonical finish repeated in MATERIAL column ('acero zincado') does NOT cause false positive
    row_repeat = SourceRow(
        source_id="FIN_REPEAT_OK",
        row_index=1,
        sheet="MTO",
        row_number=51,
        item="FP2",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado",
        material_col="acero zincado",
        medida_col="M12x50",
        quantity=30.0,
        unit="uds",
    )
    llm_repeat = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, zincado",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zincado")],
                ),
            )
        ]
    )
    _, comps_rep = _run_deterministic(row_repeat, llm_repeat)
    assert comps_rep[0].acabado == "CINCADO"
    assert comps_rep[0].status == ComponentStatus.RESUELTA


def test_hyphenated_coatings_detected_when_omitted_and_normalized_when_extracted() -> None:
    from src.normalization import detect_finish_mentions

    assert [m[2] for m in detect_finish_mentions("Bolt M12x50 hot-dip-galvanized", RULES)] == [
        "HOT-DIP-GALVANIZED"
    ]
    assert [m[2] for m in detect_finish_mentions("Bolt M12x50 ptfe-coated", RULES)] == [
        "PTFE",
        "COATED",
    ]
    assert [m[2] for m in detect_finish_mentions("Bolt M12x50 zinc-plated", RULES)] == [
        "ZINC-PLATED"
    ]
    # Ensure part codes like BL-01 or grade A4-70 do not false-positive
    assert detect_finish_mentions("Bolt A4-70 BL-01 M12x50", RULES) == []

    # End-to-end 1: hot-dip-galvanized omitted -> blocked, NEVER approved as uncoated ''
    row = SourceRow(
        source_id="FIN_HYPH_1",
        row_index=0,
        sheet="MTO",
        row_number=60,
        item="FH1",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, hot-dip-galvanized",
        material_col="acero",
        medida_col="M12x50",
        quantity=40.0,
        unit="uds",
    )
    llm_omit = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, hot-dip-galvanized",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_omit)
    assert comps[0].acabado is None
    assert comps[0].status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "acabado"
        for r in comps[0].review_reasons
    )

    # End-to-end 2: hot-dip-galvanized extracted -> normalizes to GALVANIZADO EN CALIENTE and resolves
    llm_ok = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, hot-dip-galvanized",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "hot-dip-galvanized")],
                ),
            )
        ]
    )
    _, comps_ok = _run_deterministic(row, llm_ok)
    assert comps_ok[0].acabado == "GALVANIZADO EN CALIENTE"
    assert comps_ok[0].status == ComponentStatus.RESUELTA


def test_coating_qualifier_dropped_blocks_approval() -> None:
    # 1. Source says 'yellow zinc plated' (BICROMATADO), extractor drops 'yellow' and extracts only 'zinc plated'
    row = SourceRow(
        source_id="FIN_QUAL_1",
        row_index=0,
        sheet="MTO",
        row_number=70,
        item="FQ1",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, yellow zinc plated",
        material_col="acero",
        medida_col="M12x50",
        quantity=25.0,
        unit="uds",
    )
    llm_dropped_qual = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, yellow zinc plated",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zinc plated")],
                ),
            )
        ]
    )
    _, comps = _run_deterministic(row, llm_dropped_qual)
    c = comps[0]
    assert c.acabado is None
    assert c.status == ComponentStatus.REVISION_MANUAL
    assert any(
        r.code == ReviewReasonCode.EXTRACTION_UNCERTAIN and r.attribute == "acabado"
        for r in c.review_reasons
    )
    acabado_trace = next(t for t in c.trace if t.attribute == "acabado")
    assert acabado_trace.evidence_verified is False

    # 2. Hyphenated variant 'yellow-zinc-plated' with only 'zinc-plated' extracted -> also blocked
    row_h = SourceRow(
        source_id="FIN_QUAL_2",
        row_index=1,
        sheet="MTO",
        row_number=71,
        item="FQ2",
        descripcion="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, yellow-zinc-plated",
        material_col="acero",
        medida_col="M12x50",
        quantity=25.0,
        unit="uds",
    )
    llm_dropped_h = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, yellow-zinc-plated",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "zinc-plated")],
                ),
            )
        ]
    )
    _, comps_h = _run_deterministic(row_h, llm_dropped_h)
    assert comps_h[0].acabado is None
    assert comps_h[0].status == ComponentStatus.REVISION_MANUAL

    # 3. Full phrase 'yellow zinc plated' extracted -> resolves cleanly as BICROMATADO
    llm_full = LLMRowExtraction(
        components=[
            LLMRawComponent(
                component_span="Tornillo hexagonal acero DIN 933 M12 x 50 mm, 8.8, yellow zinc plated",
                role="primary",
                attributes=LLMRawAttributes(
                    nombre=[_ev("DESCRIPCION", "Tornillo hexagonal")],
                    material=[_ev("DESCRIPCION", "acero")],
                    norma=[_ev("DESCRIPCION", "DIN 933")],
                    medida=[_ev("DESCRIPCION", "M12 x 50 mm")],
                    calidad=[_ev("DESCRIPCION", "8.8")],
                    acabado=[_ev("DESCRIPCION", "yellow zinc plated")],
                ),
            )
        ]
    )
    _, comps_full = _run_deterministic(row, llm_full)
    assert comps_full[0].acabado == "BICROMATADO"
    assert comps_full[0].status == ComponentStatus.RESUELTA
