"""Policy Gate determinista y revalidación tras edición humana.

Distingue reglas duras de catálogo (config/rules.yaml) de políticas provisionales
versionadas (config/policy.yaml). Separa falta de datos en origen
(MISSING_SOURCE_DATA) de incertidumbre del sistema (EXTRACTION_UNCERTAIN)
y de políticas sin confirmar (POLICY_UNDEFINED).
"""

from __future__ import annotations

import math
from typing import Any, Optional

from src.normalization import (
    normalize_acabado,
    normalize_calidad,
    normalize_material,
    normalize_nombre,
    normalize_norma,
    parse_longitud_literal,
    parse_medida_literal,
)
from src.schemas import (
    ComponentStatus,
    HumanEdit,
    NormalizedComponent,
    ReviewReason,
    ReviewReasonCode,
    RowIncident,
)

# Atributos editables desde la interfaz de revisión
EDITABLE_FIELDS: tuple[str, ...] = (
    "nombre",
    "material",
    "calidad",
    "medida",
    "longitud",
    "unidad_longitud",
    "norma",
    "acabado",
    "multiplicador",
)

# Unidades físicas de conteo normalizadas válidas producidas por la ingesta
_VALID_NORMALIZED_COUNT_UNITS: set[str] = {"ud", "uds", "sets"}

# Campos editables cuya modificación puede resolver un bloqueo previo sobre un atributo concreto
_REASON_ATTR_FIELDS: dict[str, tuple[str, ...]] = {
    "nombre": ("nombre",),
    "material": ("material",),
    "calidad": ("calidad", "nombre"),
    "medida": ("medida",),
    "longitud": ("longitud", "unidad_longitud", "nombre"),
    "norma": ("norma",),
    "acabado": ("acabado",),
    "cantidad_final": ("multiplicador",),
}


def _has_reason_for_attr(reasons: list[ReviewReason], attribute: str) -> bool:
    return any(r.attribute == attribute for r in reasons)


def _is_positive_number_str(val: Optional[str]) -> bool:
    if val is None or not str(val).strip():
        return False
    s = str(val).strip()
    if "/" in s:
        # Fracción en pulgadas (ej. '1-1/2' o '3/4')
        try:
            parts = s.replace("-", " ").split()
            total = 0.0
            for part in parts:
                if "/" in part:
                    num, den = part.split("/", 1)
                    total += float(num) / float(den)
                else:
                    total += float(part)
            return math.isfinite(total) and total > 0
        except (ValueError, ZeroDivisionError):
            return False
    try:
        num = float(s.replace(",", "."))
        return math.isfinite(num) and num > 0
    except ValueError:
        return False


def evaluate_policy_gate(
    component: NormalizedComponent,
    rules: dict[str, Any],
    policy: dict[str, Any],
    *,
    allow_missing_quality_exception: bool = False,
    exception_reason: Optional[str] = None,
) -> NormalizedComponent:
    """Evalúa todas las reglas duras y políticas versionadas sobre un componente."""
    policies = policy.get("policies", {})
    reasons = list(component.review_reasons)

    # Deduplicación auxiliar para evitar motivos repetidos al revalidar
    def _add_reason(reason: ReviewReason) -> None:
        key = (reason.code, reason.attribute, reason.policy_id, reason.message)
        existing = {(r.code, r.attribute, r.policy_id, r.message) for r in reasons}
        if key not in existing:
            reasons.append(reason)

    # 1. Nombre identificable (obligatorio MVP)
    canonical_nombres = set(rules["nombre"]["canonical_values"])
    if not component.nombre:
        if not _has_reason_for_attr(reasons, "nombre"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.MISSING_SOURCE_DATA,
                    attribute="nombre",
                    message="Nombre/tipo de componente ausente o no identificable.",
                    rule_ref="SPEC-TYPE-01",
                )
            )
    elif component.nombre not in canonical_nombres:
        _add_reason(
            ReviewReason(
                code=ReviewReasonCode.RULE_VIOLATION,
                attribute="nombre",
                message=f"Nombre '{component.nombre}' fuera del catálogo oficial.",
                rule_ref="SPEC-TYPE-01",
            )
        )

    # 2. Medida obligatoria (MVP)
    if not component.medida:
        if not _has_reason_for_attr(reasons, "medida"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.MISSING_SOURCE_DATA,
                    attribute="medida",
                    message="Medida ausente y no extrapolable en el set.",
                    rule_ref="SPEC-DIM-01",
                )
            )

    # 3. Longitud (obligatoria salvo tuerca y arandela -> N/A)
    not_applicable_types = set(rules["longitud"]["not_applicable_for"])
    valid_len_units = set(rules["longitud"]["valid_units"])
    if component.nombre in not_applicable_types:
        if component.longitud not in (None, "N/A"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.RULE_VIOLATION,
                    attribute="longitud",
                    message=(
                        f"Longitud debe ser 'N/A' para {component.nombre}, "
                        f"recibido '{component.longitud}'."
                    ),
                    rule_ref="SPEC-LEN-01",
                )
            )
        else:
            component.longitud = "N/A"
            component.unidad_longitud = None
    elif component.nombre is not None:
        if not component.longitud or component.longitud == "N/A":
            if not _has_reason_for_attr(reasons, "longitud"):
                _add_reason(
                    ReviewReason(
                        code=ReviewReasonCode.MISSING_SOURCE_DATA,
                        attribute="longitud",
                        message=f"Longitud obligatoria ausente para {component.nombre}.",
                        rule_ref="SPEC-LEN-01",
                    )
                )
        elif not _is_positive_number_str(component.longitud):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.RULE_VIOLATION,
                    attribute="longitud",
                    message=f"Longitud inválida (debe ser numérica positiva): '{component.longitud}'.",
                    rule_ref="SPEC-LEN-01",
                )
            )
        elif component.unidad_longitud not in valid_len_units:
            if not _has_reason_for_attr(reasons, "longitud"):
                _add_reason(
                    ReviewReason(
                        code=ReviewReasonCode.POLICY_UNDEFINED,
                        attribute="longitud",
                        message=(
                            f"Unidad de longitud ausente o no válida ('{component.unidad_longitud}'); "
                            f"esperado {sorted(valid_len_units)}."
                        ),
                        policy_id="longitud_sin_unidad_pulgadas",
                        rule_ref="SPEC-LEN-01 / POL-LEN-UNIT",
                    )
                )

    # 4. Calidad (regla dura oficial §5 + coherencias)
    if not component.calidad:
        if allow_missing_quality_exception and exception_reason and exception_reason.strip():
            # Excepción humana explícita autorizada por SPEC-QUAL-01
            pass
        elif not _has_reason_for_attr(reasons, "calidad"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.MISSING_SOURCE_DATA,
                    attribute="calidad",
                    message=(
                        "Calidad ausente en el MTO (regla obligatoria de revisión manual; "
                        "requiere confirmación humana o excepción explícita)."
                    ),
                    rule_ref="SPEC-QUAL-01",
                )
            )
    else:
        # Regla dura oficial: 8 (G8) y 10 (G9) solo aplican a tuercas
        if component.grupo_calidad in ("G8", "G9") and component.nombre and component.nombre != "TUERCA":
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.RULE_VIOLATION,
                    attribute="calidad",
                    message=(
                        f"Calidad '{component.calidad}' ({component.grupo_calidad}) solo aplica a TUERCA, "
                        f"no a {component.nombre}."
                    ),
                    rule_ref="SPEC-QUAL-01",
                )
            )
        # Política provisional §4: tuerca con calidad de tornillo 8.8 / 10.9 / 12.9
        nut_coherence_pol = policies.get("coherencia_tuerca_calidad_tornillo", {})
        if (
            nut_coherence_pol.get("action") == "review"
            and component.nombre == "TUERCA"
            and component.grupo_calidad in ("G5", "G6", "G7")
        ):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.POLICY_UNDEFINED,
                    attribute="calidad",
                    message=(
                        f"Tuerca con calidad de tornillo '{component.calidad}' ({component.grupo_calidad}); "
                        "bloqueada por política provisional de coherencia hasta confirmación de negocio."
                    ),
                    policy_id="coherencia_tuerca_calidad_tornillo",
                    rule_ref="POL-QUAL-COH",
                )
            )

    # 5. Material (política provisional §4)
    mat_pol = policies.get("material_ausente", {})
    if not component.material:
        if mat_pol.get("action") == "review" and not _has_reason_for_attr(reasons, "material"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.POLICY_UNDEFINED,
                    attribute="material",
                    message=(
                        "Material ausente en el MTO. Bajo política provisional no se deriva "
                        "desde calidad ni norma sin tabla autorizada."
                    ),
                    policy_id="material_ausente",
                    rule_ref="SPEC-MAT-01 / POL-MAT-REQ",
                )
            )

    # 6. Norma (política provisional §4)
    norma_pol = policies.get("norma_ausente", {})
    if not component.norma:
        if norma_pol.get("action") == "review" and not _has_reason_for_attr(reasons, "norma"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.POLICY_UNDEFINED,
                    attribute="norma",
                    message=(
                        "Norma ausente en el MTO. Bloqueado por política provisional hasta "
                        "confirmar si puede comprarse sin norma."
                    ),
                    policy_id="norma_ausente",
                    rule_ref="SPEC-STD-01 / POL-STD-REQ",
                )
            )

    # 7. Acabado (ausencia real '' es válida y NO bloquea; None implica ambigüedad/error)
    valid_acabados = set(rules["acabado"]["canonical_values"]) | {""}
    if component.acabado is None:
        if not _has_reason_for_attr(reasons, "acabado"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="acabado",
                    message="No se pudo confirmar si el componente lleva acabado o ausencia real.",
                    rule_ref="SPEC-FIN-01",
                )
            )
    elif component.acabado not in valid_acabados:
        _add_reason(
            ReviewReason(
                code=ReviewReasonCode.RULE_VIOLATION,
                attribute="acabado",
                message=f"Acabado '{component.acabado}' fuera de los 7 acabados oficiales.",
                rule_ref="SPEC-FIN-01",
            )
        )

    # 8. Cantidad final válida (finita y > 0), multiplicador finito (si existe) y unidad física de conteo válida
    if (
        component.unidad is None
        or component.unidad.strip().lower() not in _VALID_NORMALIZED_COUNT_UNITS
    ):
        if not _has_reason_for_attr(reasons, "cantidad_final"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    attribute="cantidad_final",
                    message=(
                        "Unidad física ausente o incompatible con conteo de unidades/conjuntos "
                        f"('{component.unidad}'); bloqueado por control de ingesta."
                    ),
                    rule_ref="GATE-ING-01",
                )
            )
    elif component.multiplicador is not None and (
        not math.isfinite(component.multiplicador) or component.multiplicador <= 0
    ):
        if not _has_reason_for_attr(reasons, "cantidad_final"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    attribute="cantidad_final",
                    message=f"Multiplicador no finito o no positivo: '{component.multiplicador}'.",
                    rule_ref="GATE-QTY-01",
                )
            )
    elif (
        component.cantidad_final is None
        or not math.isfinite(component.cantidad_final)
        or component.cantidad_final <= 0
    ):
        if not _has_reason_for_attr(reasons, "cantidad_final"):
            _add_reason(
                ReviewReason(
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    attribute="cantidad_final",
                    message="Cantidad final ausente, no finita o no positiva.",
                    rule_ref="GATE-QTY-01",
                )
            )

    component.review_reasons = reasons
    component.status = (
        ComponentStatus.RESUELTA if len(reasons) == 0 else ComponentStatus.REVISION_MANUAL
    )
    return component


def update_set_readiness(
    components: list[NormalizedComponent],
    incidents: list[RowIncident],
) -> None:
    """Marca set_ready=True solo cuando todos los componentes del set están RESUELTA y sin incidencias."""
    incident_sources = {inc.source_id for inc in incidents}
    by_source: dict[str, list[NormalizedComponent]] = {}
    for comp in components:
        by_source.setdefault(comp.source_id, []).append(comp)

    for source_id, siblings in by_source.items():
        ready = (
            source_id not in incident_sources
            and len(siblings) > 0
            and all(c.status == ComponentStatus.RESUELTA for c in siblings)
        )
        for c in siblings:
            c.set_ready = ready


def apply_human_edit_and_revalidate(
    component: NormalizedComponent,
    edits: dict[str, Any],
    *,
    author: str,
    reason: str,
    rules: dict[str, Any],
    policy: dict[str, Any],
    allow_missing_quality_exception: bool = False,
) -> NormalizedComponent:
    """Aplica edición humana sobre una copia, renormaliza, revalida por Policy Gate y registra auditoría.

    Preserva bloqueos de ingesta (GATE-ING-01), bloqueos estructurales a nivel de fila
    (attribute=None) y bloqueos previos en atributos no modificados por la edición.
    No modifica el snapshot automático original.
    """
    if not author.strip():
        raise ValueError("El autor de la edición es obligatorio.")
    if not reason.strip():
        raise ValueError("El motivo de la edición es obligatorio.")

    updated = component.model_copy(deep=True)
    before_state = {field: getattr(updated, field) for field in EDITABLE_FIELDS}
    before_state["status"] = updated.status.value
    before_state["cantidad_final"] = updated.cantidad_final

    prior_reasons = list(updated.review_reasons)
    has_ingestion_blocker = any(r.rule_ref == "GATE-ING-01" for r in prior_reasons)
    edit_errors: list[ReviewReason] = []

    if "nombre" in edits:
        raw_n = (edits["nombre"] or "").strip()
        if raw_n:
            norm_n, _ = normalize_nombre(raw_n, rules)
            updated.nombre = norm_n or raw_n.upper()
        else:
            updated.nombre = None

    if "material" in edits:
        raw_m = (edits["material"] or "").strip()
        if raw_m:
            norm_m, _ = normalize_material(raw_m, rules)
            updated.material = norm_m or raw_m.upper()
        else:
            updated.material = None

    if "calidad" in edits:
        raw_q = (edits["calidad"] or "").strip()
        if raw_q:
            norm_q, grp_q, _ = normalize_calidad(raw_q, rules)
            if norm_q is not None:
                updated.calidad = norm_q
                updated.grupo_calidad = grp_q
            else:
                # Permitir grado externo introducido por comprador (p. ej. B7, 2H)
                updated.calidad = raw_q.upper()
                updated.grupo_calidad = None
        else:
            updated.calidad = None
            updated.grupo_calidad = None

    if "medida" in edits:
        raw_med = (edits["medida"] or "").strip()
        if raw_med:
            parsed_med, _, _, _ = parse_medida_literal(raw_med)
            updated.medida = parsed_med or raw_med
        else:
            updated.medida = None

    if "longitud" in edits or "unidad_longitud" in edits:
        raw_len = (edits.get("longitud", updated.longitud) or "").strip()
        raw_lu = (edits.get("unidad_longitud", updated.unidad_longitud) or "").strip()
        if raw_len.upper() == "N/A":
            updated.longitud = "N/A"
            updated.unidad_longitud = None
        elif raw_len:
            lv, lu, _ = parse_longitud_literal(raw_len)
            updated.longitud = lv or raw_len
            updated.unidad_longitud = raw_lu or lu or None
        else:
            updated.longitud = None
            updated.unidad_longitud = None

    if "norma" in edits:
        raw_no = (edits["norma"] or "").strip()
        if raw_no:
            norm_no, _ = normalize_norma(raw_no, rules)
            updated.norma = norm_no or raw_no.upper()
        else:
            updated.norma = None

    if "acabado" in edits:
        raw_ac = (edits["acabado"] or "").strip()
        if raw_ac == "":
            updated.acabado = ""
        else:
            norm_ac, _ = normalize_acabado(raw_ac, rules)
            updated.acabado = norm_ac or raw_ac.upper()

    if "multiplicador" in edits:
        raw_mult = edits["multiplicador"]
        if raw_mult is None or str(raw_mult).strip() == "":
            updated.multiplicador = None
            updated.cantidad_final = None
        elif isinstance(raw_mult, bool):
            updated.multiplicador = None
            updated.cantidad_final = None
            edit_errors.append(
                ReviewReason(
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    attribute="cantidad_final",
                    message=f"Multiplicador inválido (booleano): '{raw_mult}'.",
                    rule_ref="GATE-QTY-01",
                )
            )
        else:
            try:
                m_val = float(raw_mult)
                if not math.isfinite(m_val) or m_val <= 0:
                    updated.multiplicador = None
                    updated.cantidad_final = None
                    edit_errors.append(
                        ReviewReason(
                            code=ReviewReasonCode.INVALID_QUANTITY,
                            attribute="cantidad_final",
                            message=(
                                "El multiplicador editado debe ser un número finito mayor que 0 "
                                f"(recibido: '{raw_mult}')."
                            ),
                            rule_ref="GATE-QTY-01",
                        )
                    )
                else:
                    updated.multiplicador = m_val
                    has_valid_unit = (
                        updated.unidad is not None
                        and updated.unidad.strip().lower() in _VALID_NORMALIZED_COUNT_UNITS
                    )
                    if (
                        not has_ingestion_blocker
                        and has_valid_unit
                        and updated.cantidad_original is not None
                        and math.isfinite(updated.cantidad_original)
                        and updated.cantidad_original > 0
                    ):
                        calc_qty = updated.cantidad_original * m_val
                        if math.isfinite(calc_qty) and calc_qty > 0:
                            updated.cantidad_final = calc_qty
                        else:
                            updated.cantidad_final = None
                            edit_errors.append(
                                ReviewReason(
                                    code=ReviewReasonCode.INVALID_QUANTITY,
                                    attribute="cantidad_final",
                                    message=(
                                        "La cantidad final calculada no es finita "
                                        f"(multiplicador '{raw_mult}' provoca desbordamiento)."
                                    ),
                                    rule_ref="GATE-QTY-01",
                                )
                            )
                    else:
                        updated.cantidad_final = None
            except (ValueError, TypeError, OverflowError):
                updated.multiplicador = None
                updated.cantidad_final = None
                edit_errors.append(
                    ReviewReason(
                        code=ReviewReasonCode.INVALID_QUANTITY,
                        attribute="cantidad_final",
                        message=f"Multiplicador inválido: '{raw_mult}'.",
                        rule_ref="GATE-QTY-01",
                    )
                )

    # Preservar bloqueos de ingesta, de composición a nivel de fila y de atributos no modificados
    preserved_reasons: list[ReviewReason] = []
    for r in prior_reasons:
        if r.rule_ref == "GATE-ING-01" or r.attribute is None:
            preserved_reasons.append(r)
            continue
        if (
            r.attribute == "calidad"
            and r.code == ReviewReasonCode.MISSING_SOURCE_DATA
            and allow_missing_quality_exception
            and reason.strip()
        ):
            continue
        mapped_fields = _REASON_ATTR_FIELDS.get(r.attribute, ())
        if not mapped_fields or all(getattr(updated, f) == before_state[f] for f in mapped_fields):
            preserved_reasons.append(r)

    updated.review_reasons = preserved_reasons + edit_errors

    evaluate_policy_gate(
        updated,
        rules,
        policy,
        allow_missing_quality_exception=allow_missing_quality_exception,
        exception_reason=reason,
    )

    if updated.status == ComponentStatus.RESUELTA:
        if allow_missing_quality_exception and not updated.calidad:
            updated.resolution_origin = "human_exception"
        else:
            updated.resolution_origin = "human_edit"
    else:
        updated.resolution_origin = "human_edit"

    after_state = {field: getattr(updated, field) for field in EDITABLE_FIELDS}
    after_state["status"] = updated.status.value
    after_state["cantidad_final"] = updated.cantidad_final
    after_state["resolution_origin"] = updated.resolution_origin

    updated.human_edits.append(
        HumanEdit(
            author=author.strip(),
            reason=reason.strip(),
            before=before_state,
            after=after_state,
            allow_missing_quality_exception=allow_missing_quality_exception,
        )
    )
    return updated
