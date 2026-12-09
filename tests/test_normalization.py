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
