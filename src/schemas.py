"""Contratos de datos Pydantic v2 para MTO Intelligence.

Separa explícitamente entrada (SourceRow), salida cruda del extractor LLM
(LLMRowExtraction / RawComponent), evidencia (Evidence), resultado normalizado
y validado (NormalizedComponent), auditoría humana (HumanEdit) y ejecución
completa (RunResult).
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, ConfigDict


class EvidenceScope(str, Enum):
    """Ámbito de una evidencia textual dentro de la fila MTO."""

    COMPONENT = "component"
    ROW = "row"
    AMBIGUOUS = "ambiguous"


class ComponentStatus(str, Enum):
    """Estado oficial de resolución de un componente."""

    RESUELTA = "RESUELTA"
    REVISION_MANUAL = "REVISION_MANUAL"


class ReviewReasonCode(str, Enum):
    """Códigos auditables de revisión manual por origen y tipo de bloqueo."""

    MISSING_SOURCE_DATA = "MISSING_SOURCE_DATA"
    EXTRACTION_UNCERTAIN = "EXTRACTION_UNCERTAIN"
    AMBIGUOUS_SCOPE = "AMBIGUOUS_SCOPE"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    RULE_VIOLATION = "RULE_VIOLATION"
    POLICY_UNDEFINED = "POLICY_UNDEFINED"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"


class SourceRow(BaseModel):
    """Fila original ingerida desde el Excel MTO."""

    source_id: str = Field(..., description="ID estable independiente de ITEM.")
    row_index: int = Field(..., ge=0, description="Índice ordinal de lectura para preservar orden.")
    sheet: str
    row_number: int = Field(..., ge=1, description="Número de fila 1-based en Excel.")
    item: Optional[str] = None
    descripcion: str = ""
    material_col: str = ""
    medida_col: str = ""
    raw_cells: dict[str, Any] = Field(default_factory=dict)
    quantity: Optional[float] = None
    quantity_raw: Optional[str] = None
    unit: Optional[str] = None
    unit_raw: Optional[str] = None
    ingestion_errors: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    """Fragmento literal extraído de una columna concreta de la fila."""

    column: Literal["DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"]
    literal: str
    start_offset: Optional[int] = None
    end_offset: Optional[int] = None
    scope: EvidenceScope = EvidenceScope.COMPONENT
    component_ref: Optional[str] = None
    verified: Optional[bool] = None
    verification_note: Optional[str] = None


# --- Esquema específico para Structured Outputs del LLM (sin dicts arbitrarios) ---

class LLMEvidenceItem(BaseModel):
    """Evidencia literal devuelta por el extractor LLM."""

    column: Literal["DESCRIPCION", "MATERIAL", "MEDIDA"]
    literal: str = Field(..., description="Subcadena literal EXACTA presente en la columna indicada.")
    scope: Literal["component", "row", "ambiguous"] = Field(
        ...,
        description=(
            "'component' si aplica inequívocamente solo a este componente; "
            "'row' si aparece a nivel global de fila/columna; "
            "'ambiguous' si no está claro a qué componentes del set aplica."
        ),
    )


class LLMRawAttributes(BaseModel):
    """Los 7 atributos literales de un componente (nunca normalizar en el LLM)."""

    nombre: list[LLMEvidenceItem] = Field(default_factory=list)
    material: list[LLMEvidenceItem] = Field(default_factory=list)
    calidad: list[LLMEvidenceItem] = Field(default_factory=list)
    medida: list[LLMEvidenceItem] = Field(default_factory=list)
    longitud: list[LLMEvidenceItem] = Field(default_factory=list)
    norma: list[LLMEvidenceItem] = Field(default_factory=list)
    acabado: list[LLMEvidenceItem] = Field(default_factory=list)


class LLMRawComponent(BaseModel):
    """Componente individual identificado en la fila por el extractor LLM."""

    component_span: str = Field(
        ...,
        description="Fragmento literal exacto de la fila que menciona e identifica este componente.",
    )
    role: Literal["primary", "secondary"] = Field(
        ...,
        description="'primary' para el componente principal o único; 'secondary' para acompañantes en un set (p. ej. tuercas/arandelas con 'W/2', 'con', 'with').",
    )
    attributes: LLMRawAttributes
    multiplicity_literal: Optional[str] = Field(
        default=None,
        description="Cantidad explícita por set (ej. '2', 'W/2', '1') SOLO si aparece escrita para este componente; null si no aparece.",
    )
    multiplicity_column: Optional[Literal["DESCRIPCION", "MATERIAL", "MEDIDA"]] = None
    ambiguity_notes: list[str] = Field(
        default_factory=list,
        description="Notas breves sobre cualquier duda de alcance, multiplicidad o asignación.",
    )


class LLMRowExtraction(BaseModel):
    """Salida estructurada completa del agente extractor para una fila."""

    components: list[LLMRawComponent] = Field(
        default_factory=list,
        description="Lista de 0..N componentes de tornillería mencionados explícitamente en la fila.",
    )
    row_level_attributes: LLMRawAttributes = Field(
        default_factory=LLMRawAttributes,
        description="Atributos presentes en la fila/columnas cuyo alcance es global o dudoso respecto a los componentes del set.",
    )
    row_ambiguity_notes: list[str] = Field(default_factory=list)


# --- Modelos internos tras adaptación/verificación ---

ATTRIBUTE_NAMES: tuple[str, ...] = (
    "nombre",
    "material",
    "calidad",
    "medida",
    "longitud",
    "norma",
    "acabado",
)


class RawComponent(BaseModel):
    """Componente extraído enriquecido con IDs deterministas y evidencias verificables."""

    component_id: str
    source_id: str
    component_index: int = Field(..., ge=0)
    role: Literal["primary", "secondary"] = "primary"
    component_span: str
    span_column: Literal["DESCRIPCION", "MATERIAL", "MEDIDA"] = "DESCRIPCION"
    span_verified: Optional[bool] = None
    attributes: dict[str, list[Evidence]] = Field(
        default_factory=lambda: {k: [] for k in ATTRIBUTE_NAMES}
    )
    multiplicity_literal: Optional[str] = None
    multiplicity_evidence: Optional[Evidence] = None
    ambiguity_codes: list[str] = Field(default_factory=list)


class RowExtractionResult(BaseModel):
    """Resultado completo de la fase de extracción para una fila."""

    source_id: str
    components: list[RawComponent] = Field(default_factory=list)
    row_level_attributes: dict[str, list[Evidence]] = Field(
        default_factory=lambda: {k: [] for k in ATTRIBUTE_NAMES}
    )
    row_ambiguity_notes: list[str] = Field(default_factory=list)
    composition_uncertain: bool = False
    composition_notes: list[str] = Field(default_factory=list)
    failed: bool = False
    error_message: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    reasoning_tokens: int = 0
    duration_s: float = 0.0
    retries_used: int = 0


class ReviewReason(BaseModel):
    """Motivo auditable de revisión manual vinculado a atributo y origen."""

    code: ReviewReasonCode
    attribute: Optional[str] = None
    message: str
    policy_id: Optional[str] = None
    rule_ref: Optional[str] = None


class TraceStep(BaseModel):
    """Paso de trazabilidad desde evidencia literal hasta valor normalizado."""

    attribute: str
    raw_literals: list[str] = Field(default_factory=list)
    evidence_verified: Optional[bool] = None
    rule_or_policy: str
    normalized_value: Optional[str] = None
    note: Optional[str] = None


class HumanEdit(BaseModel):
    """Registro auditable de una edición humana sobre un componente."""

    timestamp_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    author: str
    reason: str
    before: dict[str, Any]
    after: dict[str, Any]
    allow_missing_quality_exception: bool = False


class NormalizedComponent(BaseModel):
    """Componente normalizado, validado por Policy Gate y trazado."""

    model_config = ConfigDict(use_enum_values=False)

    source_id: str
    component_id: str
    row_index: int
    component_index: int
    sheet: str
    row_number: int
    item: Optional[str] = None
    role: Literal["primary", "secondary"] = "primary"
    component_span: str = ""

    # 7 atributos normalizados:
    # - None = ausente o no resoluble
    # - longitud == "N/A" = no aplicable (TUERCA / ARANDELA)
    # - acabado == "" = ausencia real verificada (valor válido)
    nombre: Optional[str] = None
    material: Optional[str] = None
    calidad: Optional[str] = None
    calidad_original: Optional[str] = None
    grupo_calidad: Optional[str] = None
    medida: Optional[str] = None
    longitud: Optional[str] = None
    unidad_longitud: Optional[str] = None
    norma: Optional[str] = None
    norma_original: Optional[str] = None
    acabado: Optional[str] = None

    # Cantidades
    multiplicador: Optional[float] = None
    cantidad_original: Optional[float] = None
    cantidad_final: Optional[float] = None
    unidad: Optional[str] = None

    # Resolución y auditoría
    status: ComponentStatus = ComponentStatus.REVISION_MANUAL
    resolution_origin: Literal["automatic", "human_edit", "human_exception"] = "automatic"
    review_reasons: list[ReviewReason] = Field(default_factory=list)
    trace: list[TraceStep] = Field(default_factory=list)
    evidences: dict[str, list[Evidence]] = Field(
        default_factory=lambda: {k: [] for k in ATTRIBUTE_NAMES}
    )
    set_ready: bool = False
    policy_version: str
    rules_version: str
    human_edits: list[HumanEdit] = Field(default_factory=list)


class RowIncident(BaseModel):
    """Incidencia a nivel de fila (ingesta inválida, 0 componentes, fallo API, composición dudosa)."""

    source_id: str
    sheet: str
    row_number: int
    item: Optional[str] = None
    code: ReviewReasonCode
    message: str
    raw_cells: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    """Contabilidad acumulada de tokens en toda la ejecución (incluyendo reintentos)."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    reasoning_tokens: int = 0
    api_calls: int = 0
    retries: int = 0
    rows_missing_usage: int = 0


class CostSummary(BaseModel):
    """Coste estimado de inferencia calculado a partir de tokens reales y pricing.yaml."""

    measured: bool = False
    estimated_cost_usd: Optional[float] = None
    estimated_cost_eur: Optional[float] = None
    cost_per_row_eur: Optional[float] = None
    pricing_version: Optional[str] = None
    exchange_rate_eur_per_usd: Optional[float] = None
    note: str = "NO_MEDIDO"


class RunTimings(BaseModel):
    """Tiempos reales de reloj del pipeline."""

    started_at_utc: str
    finished_at_utc: str
    total_wall_seconds: float
    ingestion_seconds: float = 0.0
    extraction_seconds: float = 0.0
    processing_seconds: float = 0.0
    rows_per_minute: Optional[float] = None


class RunResult(BaseModel):
    """Resultado completo de una ejecución del pipeline."""

    run_id: str
    input_file: str
    model_id: str
    provider: str
    policy_version: str
    rules_version: str
    source_rows: list[SourceRow] = Field(default_factory=list)
    components: list[NormalizedComponent] = Field(default_factory=list)
    row_incidents: list[RowIncident] = Field(default_factory=list)
    automatic_snapshot_path: Optional[str] = None
    timings: RunTimings
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    cost: CostSummary = Field(default_factory=CostSummary)
    rows_attempted: int = 0
    rows_succeeded: int = 0
    rows_failed: int = 0
