"""Normalización determinista de atributos y cálculo de cantidades.

Todas las equivalencias se cargan desde config/rules.yaml y las decisiones
abiertas desde config/policy.yaml. No se incorporan equivalencias externas no
autorizadas.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from src.evidence import strip_accents_upper
from src.schemas import (
    ATTRIBUTE_NAMES,
    Evidence,
    EvidenceScope,
    NormalizedComponent,
    RawComponent,
    ReviewReason,
    ReviewReasonCode,
    RowExtractionResult,
    SourceRow,
    TraceStep,
)

# Palabras numéricas básicas para multiplicidad explícita
_WORD_NUMBERS: dict[str, int] = {
    "UN": 1,
    "UNA": 1,
    "UNO": 1,
    "ONE": 1,
    "DOS": 2,
    "TWO": 2,
    "TRES": 3,
    "THREE": 3,
    "CUATRO": 4,
    "FOUR": 4,
    "CINCO": 5,
    "FIVE": 5,
    "SEIS": 6,
    "SIX": 6,
}

# Regex de formatos de medida y longitud (anclados con fullmatch para no truncar unidades ni segmentos)
_NUM = r"\d+(?:[.,]\d+)?"
# Fracciones o enteros en pulgadas, opcionalmente compuestos (ej. 7/8", 1", 1-1/4", 1 1/4")
_INCH_VAL = r"(?:\d+\s*[- ]\s*\d+/\d+|\d+/\d+|\d+(?:[.,]\d+)?)"
_INCH_UNIT = r"(?:\"|''|IN|INCH(?:ES)?|PULG(?:ADAS?)?)"
_LEN_UNIT = r"(?:MM|\"|''|IN|INCH(?:ES)?|PULG(?:ADAS?)?)"

_METRIC_MX_L_FULL_RE = re.compile(
    rf"M\s*(?P<diam>{_NUM})\s*[xX×]\s*(?P<len>{_INCH_VAL})\s*"
    rf"(?:(?P<lunit>{_LEN_UNIT})(?:\s*LG)?|(?P<lg>LG))?",
    flags=re.IGNORECASE,
)
_METRIC_ONLY_FULL_RE = re.compile(
    rf"M\s*(?P<diam>{_NUM})",
    flags=re.IGNORECASE,
)
_IMPERIAL_X_L_FULL_RE = re.compile(
    rf"(?P<diam>{_INCH_VAL})\s*(?P<dunit>{_INCH_UNIT})\s*[xX×]\s*"
    rf"(?P<len>{_INCH_VAL})\s*(?:(?P<lunit>{_LEN_UNIT})(?:\s*LG)?|(?P<lg>LG))?",
    flags=re.IGNORECASE,
)
_IMPERIAL_ONLY_FULL_RE = re.compile(
    rf"(?P<diam>{_INCH_VAL})\s*(?P<dunit>{_INCH_UNIT})",
    flags=re.IGNORECASE,
)
_STANDALONE_LENGTH_FULL_RE = re.compile(
    rf"(?:L\s*=\s*)?(?P<len>{_INCH_VAL})\s*(?:(?P<lunit>{_LEN_UNIT})(?:\s*LG)?|(?P<lg>LG))?",
    flags=re.IGNORECASE,
)

# Comprueba si un texto fuente contiene un MxL métrico genuinamente sin unidad ni tercer segmento
_UNITLESS_MXL_IN_TEXT_RE = re.compile(
    r"(?<![A-Za-z0-9])M\s*(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)"
    r"(?![A-Za-z0-9.,/\"'×\-])"
    r"(?!\s*(?:[xX×]|\"|''|(?:MM|CM|DM|KM|M|IN|INCH(?:ES)?|PULG(?:ADAS?)?|FT)\b))",
    flags=re.IGNORECASE,
)

# Expresión completa de multiplicidad (anclada con fullmatch; rechaza M20, DIN 934, 8.8, 20 mm, 2H)
_WORD_NUM_PATTERN = "|".join(sorted(_WORD_NUMBERS.keys(), key=len, reverse=True))
_MULTIPLICITY_FULL_RE = re.compile(
    rf"(?:(?:C/W|W/|WITH|CON|X|×)\s*)?"
    rf"(?:(?P<num>\d+)|(?P<word>{_WORD_NUM_PATTERN}))"
    rf"(?:\s*(?:X|×|UDS?\.?|PCS?\.?|EA\.?|PIEZAS?|PZAS?\.?))?"
    rf"(?:\s+(?:HEX\.?|HEXAGONAL(?:ES)?|FLAT|PLANA(?:S)?|LOCK|AUTOBLOCANTE(?:S)?|ALLEN|CILINDRIC[OA]S?))*"
    rf"(?:\s+(?:THREADED\s+RODS?|VARILLAS?\s+ROSCADAS?|STUD\s+BOLTS?|STUDS?|ESPARRAGOS?|"
    rf"TORNILLOS?|SCREWS?|BOLTS?|TUERCAS?|NUTS?|ARANDELAS?|WASHERS?))?",
    flags=re.IGNORECASE,
)

# Indicadores adicionales de recubrimiento/acabado fuera de los alias del catálogo oficial
_EXTRA_COATING_PATTERNS: tuple[str, ...] = (
    r"HOT[\s\-]+DIP(?:PED)?[\s\-]+GALVANI[SZ]ED",
    r"YELLOW[\s\-]+ZINC(?:[\s\-]+(?:PLATED|COATED))?",
    r"ZINC[\s\-]+(?:PLATED|COATED|FLAKE)",
    r"NICKEL[\s\-]+PLATED",
    r"BLACK[\s\-]+OXIDE",
    r"HOT[\s\-]+DIP(?:PED)?",
    r"ELECTRO[\s\-]?ZINCAD[OA]S?",
    r"GALVANIZAD[OA]S?",
    r"GALVANI[SZ]ED",
    r"PHOSPHAT(?:ED|ING)",
    r"CROMATAD[OA]S?",
    r"CROMAD[OA]S?",
    r"NIQUELAD[OA]S?",
    r"CADMI(?:UM|AD[OA]S?)",
    r"PTFE",
    r"TEFLON",
    r"XYLAN",
    r"SHERARDI[SZ](?:ED|AD[OA]S?)",
    r"DELTA[\s\-]?TONE",
    r"DELTA[\s\-]?PROTEKT",
    r"EPOX[IY]",
    r"PINTAD[OA]S?",
    r"PASIVAD[OA]S?",
    r"PASSIVATED",
    r"BRUNID[OA]S?",
    r"TROPICALIZAD[OA]S?",
    r"BICROMATIZAD[OA]S?",
    r"PLATED",
    r"COATED",
)


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _normalize_decimal(val: str) -> str:
    s = val.strip().replace(",", ".")
    # Evitar ceros innecesarios como '90.0' si venía entero
    if re.fullmatch(r"\d+\.0+", s):
        return s.split(".")[0]
    return s


# --- 1. Nombre ---

def normalize_nombre(literal: str, rules: dict[str, Any]) -> tuple[Optional[str], str]:
    """Normaliza Nombre según sección 3 de rules.yaml (sin distinguir subtipos)."""
    clean = _clean_space(strip_accents_upper(literal))
    if not clean:
        return None, "empty_literal"

    aliases: dict[str, str] = {}
    aliases.update(rules["nombre"]["aliases"])
    aliases.update(rules["nombre"].get("plural_aliases", {}))

    if clean in aliases:
        return aliases[clean], f"rules.nombre.exact({clean})"

    # Coincidencia por frase más larga primero (ej. STUD BOLT antes que BOLT; Tornillo hexagonal -> TORNILLO)
    matched_canonicals: set[str] = set()
    remaining = clean
    for key in sorted(aliases.keys(), key=len, reverse=True):
        pattern = rf"\b{re.escape(key)}\b"
        if re.search(pattern, remaining):
            matched_canonicals.add(aliases[key])
            remaining = re.sub(pattern, " ", remaining)

    if len(matched_canonicals) == 1:
        canonical = next(iter(matched_canonicals))
        return canonical, f"rules.nombre.phrase({clean}->{canonical})"
    if len(matched_canonicals) > 1:
        return None, f"ambiguous_multiple_types({sorted(matched_canonicals)})"
    return None, f"unrecognized_nombre({clean})"


# --- 2. Norma ---

def canonicalize_norma_code(literal: str) -> str:
    """Normaliza espaciado y mayúsculas de un código de norma sin inventar equivalencias."""
    s = _clean_space(strip_accents_upper(literal)).rstrip(".,;:")
    # Quitar grados que a veces vienen pegados (ej. 'ASTM A193, GR B7' -> 'ASTM A193')
    s = re.sub(r",?\s*\b(?:GR\.?|GRADE|GRADO)\s+[A-Z0-9]+\b.*$", "", s).strip().rstrip(",")
    # Normalizar prefijos frecuentes sin espacio (DIN931 -> DIN 931, ISO4017 -> ISO 4017)
    s = re.sub(r"^DIN\s*EN\s*(\d+)", r"DIN EN \1", s)
    s = re.sub(r"^DIN\s*(\d+)\s*([A-Z](?:-[A-Z])?)?$", lambda m: f"DIN {m.group(1)}" + (f" {m.group(2)}" if m.group(2) else ""), s)
    s = re.sub(r"^ISO\s*(\d+)", r"ISO \1", s)
    s = re.sub(r"^EN\s*(\d+)", r"EN \1", s)
    s = re.sub(r"^ASTM\s*([A-Z]\d+)", r"ASTM \1", s)
    s = re.sub(r"^ASME\s*([A-Z]\d+)", r"ASME \1", s)
    s = re.sub(r"^MSS\s*SP[-\s]*(\d+)", r"MSS SP-\1", s)
    return _clean_space(s)


def normalize_norma(literal: str, rules: dict[str, Any]) -> tuple[Optional[str], str]:
    """Normaliza Norma según sección 8 de rules.yaml (25 equivalencias exactas; DIN no listado se conserva)."""
    canon = canonicalize_norma_code(literal)
    if not canon:
        return None, "empty_literal"

    equivalences: dict[str, str] = rules["norma"]["equivalences"]
    if canon in equivalences:
        target = equivalences[canon]
        return target, f"rules.norma.equivalence({canon}->{target})"

    expected_prefixes: list[str] = rules["norma"]["expected_prefixes"]
    for prefix in sorted(expected_prefixes, key=len, reverse=True):
        if canon.startswith(f"{prefix} ") or canon.startswith(f"{prefix}-"):
            return canon, f"rules.norma.preserved({canon})"

    return None, f"unrecognized_norma_format({canon})"


# --- 3. Calidad ---

def _build_quality_lookup(rules: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Mapa normalizado -> (valor_canonico_tabla, grupo_id)."""
    lookup: dict[str, tuple[str, str]] = {}
    for group_id, cfg in rules["calidad"]["groups"].items():
        for val in cfg["values"]:
            key = _clean_space(strip_accents_upper(val))
            lookup[key] = (val, group_id)
            # Variantes menores de espacio/guion (ej. A4 70 -> A4-70, 100 HV -> 100HV)
            compact = re.sub(r"[\s\-]+", "", key)
            lookup.setdefault(compact, (val, group_id))
    return lookup


def is_known_quality_or_standard(literal: str, rules: dict[str, Any]) -> bool:
    """Devuelve True si el literal corresponde a una calidad o norma (nunca material)."""
    clean = _clean_space(strip_accents_upper(literal))
    if not clean:
        return False
    q_lookup = _build_quality_lookup(rules)
    if clean in q_lookup or re.sub(r"[\s\-]+", "", clean) in q_lookup:
        return True
    norm_val, _ = normalize_norma(literal, rules)
    if norm_val is not None:
        return True
    # Patrones como 'GR B7', 'GR 2H', 'ASTM A193 GR B7/A194 GR 2H'
    if re.search(r"\b(?:ASTM|DIN|ISO|ASME|EN|MSS\s*SP)\b", clean):
        return True
    if re.match(r"^(?:GR\.?|GRADE|GRADO|CL\.?|CLASS|CLASE)\s+[A-Z0-9]+$", clean):
        return True
    if re.fullmatch(r"(?:A[24](?:-\d{2})?|B\d+[A-Z]?|2H|L\d+|\d+\.\d+|\d{3}HV)", clean):
        return True
    return False


def normalize_calidad(
    literal: str,
    rules: dict[str, Any],
    source_context: str = "",
) -> tuple[Optional[str], Optional[str], str]:
    """Normaliza Calidad según sección 5 de rules.yaml.

    Devuelve (calidad_normalizada, grupo_calidad, nota_regla).
    """
    clean = _clean_space(strip_accents_upper(literal)).rstrip(".,;:")
    if not clean:
        return None, None, "empty_literal"

    q_lookup = _build_quality_lookup(rules)
    if clean in q_lookup:
        canonical, grp = q_lookup[clean]
        return canonical, grp, f"rules.calidad.group({grp})"

    compact = re.sub(r"[\s\-]+", "", clean)
    if compact in q_lookup:
        canonical, grp = q_lookup[compact]
        return canonical, grp, f"rules.calidad.group({grp})"

    # Comprobar prefijos explícitos de grado externo (ej. 'GR B7', 'GR. 2H', 'GRADE L7', 'ASTM B7')
    prefixes = rules["calidad"].get("external_grade_prefixes", ["GR.", "GR", "GRADE", "GRADO"])
    prefix_pat = "|".join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))
    m_ext = re.match(rf"^(?:{prefix_pat})\s+([A-Z0-9][A-Z0-9\-\.]*)$", clean)
    if m_ext:
        code = m_ext.group(1)
        # Por si era 'GR. 5' u otro token en tabla tras quitar prefijo
        if code in q_lookup:
            canonical, grp = q_lookup[code]
            return canonical, grp, f"rules.calidad.group({grp})"
        return code, None, f"rules.calidad.external_marked_grade({clean}->{code})"

    # Caso 'ASTM B7' o 'ASTM A193 GR B7' si el extractor incluyó la norma junto al grado
    m_astm_gr = re.search(rf"\b(?:{prefix_pat})\s+([A-Z0-9][A-Z0-9\-]*)\b", clean)
    if m_astm_gr:
        code = m_astm_gr.group(1)
        return code, None, f"rules.calidad.external_marked_grade({clean}->{code})"

    # Si el literal aislado (ej. 'B7' o '2H') está marcado explícitamente como grado en el texto fuente
    if source_context and re.fullmatch(r"[A-Z0-9][A-Z0-9\-]{0,7}", clean):
        ctx_upper = strip_accents_upper(source_context)
        if re.search(rf"\b(?:{prefix_pat})\s+{re.escape(clean)}\b", ctx_upper):
            return clean, None, f"rules.calidad.external_marked_in_source({clean})"

    return None, None, f"doubtful_or_unmarked_grade({clean})"


# --- 4. Material ---

def normalize_material(literal: str, rules: dict[str, Any]) -> tuple[Optional[str], str]:
    """Normaliza Material según sección 4 de rules.yaml. Rechaza grados/normas."""
    clean = _clean_space(strip_accents_upper(literal)).rstrip(".,;:")
    if not clean:
        return None, "empty_literal"

    if is_known_quality_or_standard(clean, rules):
        return None, f"rejected_quality_or_standard_as_material({clean})"

    aliases: dict[str, str] = rules["material"]["aliases"]
    if clean in aliases:
        return aliases[clean], f"rules.material.alias({clean}->{aliases[clean]})"

    # Buscar alias más largo (ACERO INOXIDABLE antes que ACERO)
    for key in sorted(aliases.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key)}\b", clean):
            return aliases[key], f"rules.material.phrase({clean}->{aliases[key]})"

    other_metals: set[str] = set(rules["material"].get("other_explicit_metals", []))
    if clean in other_metals:
        return clean, f"rules.material.other_metal({clean})"
    for metal in sorted(other_metals, key=len, reverse=True):
        if re.search(rf"\b{re.escape(metal)}\b", clean):
            return metal, f"rules.material.other_metal({metal})"

    return None, f"unrecognized_material({clean})"


# --- 5. Acabado ---

def detect_finish_mentions(
    text: str,
    rules: dict[str, Any],
) -> list[tuple[int, int, str]]:
    """Detecta menciones literales de acabados/recubrimientos (incluyendo variantes con guion)."""
    if not text or not text.strip():
        return []
    upper = strip_accents_upper(text)
    aliases: dict[str, str] = rules.get("acabado", {}).get("aliases", {})

    long_alias_patterns: list[str] = []
    short_alias_patterns: list[str] = []
    for k in sorted(aliases.keys(), key=len, reverse=True):
        if len(k) <= 2:
            short_alias_patterns.append(re.escape(k))
        else:
            tokens = k.split()
            if len(tokens) > 1:
                long_alias_patterns.append(r"[\s\-]+".join(re.escape(t) for t in tokens))
            else:
                long_alias_patterns.append(re.escape(k))

    # Frases y palabras completas: permitir guiones adyacentes (p. ej. hot-dip-galvanized, ptfe-coated, zincado-PTFE)
    # Códigos cortos de 2 letras (BL, ZN, ZP): exigir frontera alfanumérica y evitar códigos con dígito (BL-01, 01-BL)
    branches: list[str] = []
    word_or_phrase = long_alias_patterns + list(_EXTRA_COATING_PATTERNS)
    if word_or_phrase:
        branches.append(rf"(?<![A-Za-z0-9])(?:{'|'.join(word_or_phrase)})(?![A-Za-z0-9])")
    if short_alias_patterns:
        branches.append(
            rf"(?<![A-Za-z0-9/])(?<!\d-)(?:{'|'.join(short_alias_patterns)})(?![A-Za-z0-9/])(?!-\d)"
        )
    pattern = re.compile("|".join(branches))
    return [(m.start(), m.end(), m.group(0)) for m in pattern.finditer(upper)]


def normalize_acabado(literal: str, rules: dict[str, Any]) -> tuple[Optional[str], str]:
    """Normaliza Acabado según sección 9 de rules.yaml (7 acabados oficiales).

    Rechaza literales compuestos con recubrimientos no oficiales o contradictorios
    (p. ej. 'zincado PTFE' o 'zincado bicromatado') para no aprobar especificaciones incompletas.
    """
    clean = _clean_space(strip_accents_upper(literal)).rstrip(".,;:")
    if not clean:
        return None, "empty_literal"

    aliases: dict[str, str] = rules["acabado"]["aliases"]
    clean_spaced = _clean_space(clean.replace("-", " "))
    if clean in aliases:
        return aliases[clean], f"rules.acabado.alias({clean}->{aliases[clean]})"
    if clean_spaced in aliases:
        return aliases[clean_spaced], f"rules.acabado.alias({clean}->{aliases[clean_spaced]})"

    mentions = detect_finish_mentions(literal, rules)
    if mentions:
        mapped: set[str] = set()
        for _, _, m_val in mentions:
            m_norm = _clean_space(m_val.replace("-", " "))
            canon = aliases.get(m_val) or aliases.get(m_norm)
            if canon is None:
                return None, f"compound_or_unrecognized_acabado({clean})"
            mapped.add(canon)
        if len(mapped) == 1:
            target = next(iter(mapped))
            return target, f"rules.acabado.phrase({clean}->{target})"
        return None, f"conflicting_acabado_in_literal({clean}->{sorted(mapped)})"

    for key in sorted(aliases.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key)}\b", clean_spaced):
            return aliases[key], f"rules.acabado.phrase({clean}->{aliases[key]})"

    return None, f"unrecognized_acabado({clean})"


# --- 6 y 7. Medida y Longitud ---

def _canonicalize_inch(diam: str) -> str:
    d = _clean_space(diam)
    d = re.sub(r"\s*/\s*", "/", d)
    d = re.sub(r"\s*-\s*", "-", d)
    return f'{d}"'


def _canonicalize_length_value(val: str) -> str:
    v = _clean_space(val)
    if "/" in v:
        v = re.sub(r"\s*/\s*", "/", v)
        v = re.sub(r"\s*-\s*", "-", v)
        return v
    return _normalize_decimal(v)


def _canonicalize_length_unit(raw_unit: Optional[str]) -> Optional[str]:
    u = (raw_unit or "").strip().upper()
    if not u:
        return None
    if u == "MM":
        return "mm"
    if u in {'"', "''", "IN", "INCH", "INCHES", "PULG", "PULGADA", "PULGADAS"}:
        return '"'
    return None


def _strip_outer_dim_punct(text: str) -> str:
    # No eliminar comillas (" o '') porque representan pulgadas
    return _clean_space(text).strip(",;:()")


def _has_unitless_metric_mxl_in_text(text: str, medida_val: str, longitud_val: str) -> bool:
    """Comprueba si el texto fuente contiene un MxL métrico completo sin unidad ni tercer segmento."""
    if not text or not medida_val.startswith("M") or "/" in longitud_val:
        return False
    for m in _UNITLESS_MXL_IN_TEXT_RE.finditer(text):
        diam = f"M{_normalize_decimal(m.group(1))}"
        length = _normalize_decimal(m.group(2))
        if diam == medida_val and length == longitud_val:
            return True
    return False


def parse_medida_literal(literal: str) -> tuple[Optional[str], Optional[str], Optional[str], str]:
    """Parsea un literal completo de medida (opcionalmente con longitud embebida como M20x90 o 7/8\" X 130 LG).

    Usa coincidencias ancladas (fullmatch) para no descartar silenciosamente unidades ni segmentos extra
    (p. ej. 'M12 x 2\"', 'M12x1.75x60 mm', 'M12x50 cm').
    Devuelve (medida, longitud_num, unidad_longitud_explicita, formato).
    """
    s = _strip_outer_dim_punct(literal)
    if not s:
        return None, None, None, "empty"

    # 1. Métrica con longitud (MxL)
    m = _METRIC_MX_L_FULL_RE.fullmatch(s)
    if m:
        diam = f"M{_normalize_decimal(m.group('diam'))}"
        length_val = _canonicalize_length_value(m.group("len"))
        unit = _canonicalize_length_unit(m.group("lunit"))
        return diam, length_val, unit, "metric_mxl"

    # 2. Pulgadas con longitud (7/8" X 130 LG)
    m = _IMPERIAL_X_L_FULL_RE.fullmatch(s)
    if m:
        diam = _canonicalize_inch(m.group("diam"))
        length_val = _canonicalize_length_value(m.group("len"))
        unit = _canonicalize_length_unit(m.group("lunit"))
        return diam, length_val, unit, "imperial_xl"

    # 3. Solo métrica (M16)
    m = _METRIC_ONLY_FULL_RE.fullmatch(s)
    if m:
        return f"M{_normalize_decimal(m.group('diam'))}", None, None, "metric_only"

    # 4. Solo pulgadas (7/8", 1")
    m = _IMPERIAL_ONLY_FULL_RE.fullmatch(s)
    if m:
        return _canonicalize_inch(m.group("diam")), None, None, "imperial_only"

    return None, None, None, f"unrecognized_medida({s})"


def parse_longitud_literal(literal: str) -> tuple[Optional[str], Optional[str], str]:
    """Parsea un literal completo de longitud (ej. '130 LG', '90', '40 mm', '5\"', 'M20x90')."""
    s = _strip_outer_dim_punct(literal)
    if not s:
        return None, None, "empty"

    # Si el extractor puso 'M20x90' o '7/8" X 130 LG' en longitud, extraer la parte de longitud
    _, embedded_len, embedded_unit, fmt = parse_medida_literal(s)
    if embedded_len is not None:
        return embedded_len, embedded_unit, f"from_{fmt}"

    m = _STANDALONE_LENGTH_FULL_RE.fullmatch(s)
    if m:
        val = _canonicalize_length_value(m.group("len"))
        unit = _canonicalize_length_unit(m.group("lunit"))
        if unit == "mm":
            return val, "mm", "explicit_mm"
        if unit == '"':
            return val, '"', "explicit_inch"
        return val, None, "unitless"

    return None, None, f"unrecognized_longitud({s})"


# --- Multiplicidad ---

def parse_multiplicity_literal(literal: str) -> tuple[Optional[float], str]:
    """Extrae multiplicador entero positivo de una expresión completa de multiplicidad (ej. '2', 'W/2', '1', 'dos')."""
    s = _clean_space(strip_accents_upper(literal)).strip(",;:")
    if not s:
        return None, "empty"

    m = _MULTIPLICITY_FULL_RE.fullmatch(s)
    if not m:
        return None, f"unparseable_multiplicity({literal})"

    if m.group("num") is not None:
        val = int(m.group("num"))
        if val > 0:
            return float(val), f"explicit_numeric({literal}->{val})"
        return None, f"non_positive_multiplicity({literal})"

    word = m.group("word")
    if word and word in _WORD_NUMBERS:
        num = _WORD_NUMBERS[word]
        return float(num), f"explicit_word({literal}->{num})"

    return None, f"unparseable_multiplicity({literal})"


# --- Normalización completa de una fila (con sets y extrapolación controlada) ---

def _filter_evidences_for_component(
    comp_evidences: list[Evidence],
    row_evidences: list[Evidence],
    is_single_component: bool,
) -> tuple[list[Evidence], list[Evidence], list[Evidence]]:
    """Separa evidencias en (aplicables_verificadas, ambiguas_o_globales, no_verificadas).

    Regla clave:
    - En filas de 1 solo componente, el ámbito 'row' aplica inequívocamente al componente.
    - En sets (>1 componente), el ámbito 'component' prima sobre 'row'/'ambiguous';
      si un atributo no tiene evidencia 'component' pero sí 'row'/'ambiguous', NO se
      propaga automáticamente y se registra como ambiguo.
    """
    verified_direct: list[Evidence] = []
    verified_ambiguous: list[Evidence] = []
    unverified: list[Evidence] = []

    for ev in comp_evidences:
        if ev.verified is False:
            unverified.append(ev)
        elif ev.scope == EvidenceScope.COMPONENT:
            verified_direct.append(ev)
        elif is_single_component and ev.scope == EvidenceScope.ROW:
            verified_direct.append(ev)
        else:
            verified_ambiguous.append(ev)

    for ev in row_evidences:
        if ev.verified is False:
            unverified.append(ev)
        elif is_single_component and ev.scope in (EvidenceScope.ROW, EvidenceScope.COMPONENT):
            verified_direct.append(ev)
        else:
            verified_ambiguous.append(ev)

    return verified_direct, verified_ambiguous, unverified


def _find_unclaimed_finish_mentions(
    row: SourceRow,
    extraction: RowExtractionResult,
    rules: dict[str, Any],
) -> list[tuple[str, str]]:
    """Devuelve pares (columna, mencion) de acabados en la fila no reclamados por evidencias verificadas."""
    col_texts = {
        "DESCRIPCION": row.descripcion or "",
        "MATERIAL": row.material_col or "",
        "MEDIDA": row.medida_col or "",
    }
    claimed_spans_by_col: dict[str, list[tuple[int, int]]] = {c: [] for c in col_texts}
    claimed_literals_by_col: dict[str, set[str]] = {c: set() for c in col_texts}

    def _register_ev(ev: Evidence) -> None:
        if ev.verified is False or ev.column not in col_texts:
            return
        text = col_texts[ev.column]
        if ev.start_offset is not None and ev.end_offset is not None:
            s_norm = len(strip_accents_upper(text[: ev.start_offset]))
            e_norm = len(strip_accents_upper(text[: ev.end_offset]))
            claimed_spans_by_col[ev.column].append((s_norm, e_norm))
        else:
            claimed_literals_by_col[ev.column].add(strip_accents_upper(ev.literal.strip()))

    for ev in extraction.row_level_attributes.get("acabado", []):
        _register_ev(ev)
    for comp in extraction.components:
        for ev in comp.attributes.get("acabado", []):
            _register_ev(ev)

    unclaimed: list[tuple[str, str]] = []
    for col, text in col_texts.items():
        if not text:
            continue
        for m_start, m_end, m_val in detect_finish_mentions(text, rules):
            # Exigir cobertura completa de la mención (no solapamiento parcial como 'zinc plated' dentro de 'yellow zinc plated')
            covered = any(
                e_start <= m_start and m_end <= e_end
                for e_start, e_end in claimed_spans_by_col[col]
            )
            if not covered and claimed_literals_by_col[col]:
                covered = any(
                    m_val in lit
                    for lit in claimed_literals_by_col[col]
                )
            if not covered:
                unclaimed.append((col, m_val))
    return unclaimed


def _find_unclaimed_span_finishes(
    component_span: str,
    direct_evidences: list[Evidence],
    rules: dict[str, Any],
) -> list[str]:
    """Devuelve menciones de acabado dentro de component_span no cubiertas completamente por direct_evidences."""
    mentions = detect_finish_mentions(component_span, rules)
    if not mentions:
        return []
    span_upper = strip_accents_upper(component_span)
    covered_spans: list[tuple[int, int]] = []
    for ev in direct_evidences:
        if ev.verified is False or not ev.literal or not ev.literal.strip():
            continue
        lit_upper = strip_accents_upper(ev.literal.strip())
        for m in re.finditer(re.escape(lit_upper), span_upper):
            covered_spans.append((m.start(), m.end()))

    unclaimed: list[str] = []
    for m_start, m_end, m_val in mentions:
        if not any(e_start <= m_start and m_end <= e_end for e_start, e_end in covered_spans):
            unclaimed.append(m_val)
    return unclaimed


def normalize_row_components(
    row: SourceRow,
    extraction: RowExtractionResult,
    rules: dict[str, Any],
    policy: dict[str, Any],
) -> list[NormalizedComponent]:
    """Normaliza todos los componentes de una fila y calcula cantidades y trazas."""
    if extraction.failed or not extraction.components:
        return []

    rules_version = str(rules.get("rules_version", "unknown"))
    policy_version = str(policy.get("policy_version", "unknown"))
    policies = policy.get("policies", {})

    is_single = len(extraction.components) == 1
    normalized_list: list[NormalizedComponent] = []
    # Guardar metadatos temporales por componente para extrapolación de medida y detección de conflictos de longitud
    explicit_medida_indices: list[int] = []
    embedded_lengths: dict[int, list[tuple[Optional[str], Optional[str], str]]] = {}
    unclaimed_row_finishes = _find_unclaimed_finish_mentions(row, extraction, rules)
    full_source_context = f"{row.descripcion} | {row.material_col} | {row.medida_col}"

    for idx, raw_comp in enumerate(extraction.components):
        reasons: list[ReviewReason] = []
        traces: list[TraceStep] = []
        comp_evidences: dict[str, list[Evidence]] = {k: [] for k in ATTRIBUTE_NAMES}

        if extraction.composition_uncertain:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute=None,
                    message="Incertidumbre en composición del set: "
                    + "; ".join(extraction.composition_notes),
                    rule_ref="GATE-EVID-01",
                )
            )
        if raw_comp.span_verified is False:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="nombre",
                    message=f"Fragmento de componente no verificado en origen: '{raw_comp.component_span}'.",
                    rule_ref="GATE-EVID-01",
                )
            )

        # --- 1. NOMBRE ---
        direct, ambig, unver = _filter_evidences_for_component(
            raw_comp.attributes.get("nombre", []),
            extraction.row_level_attributes.get("nombre", []),
            is_single,
        )
        comp_evidences["nombre"] = direct + ambig + unver
        nombre_val: Optional[str] = None
        if unver:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="nombre",
                    message=f"Evidencia de nombre no verificada: {[e.literal for e in unver]}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        nombre_candidates: set[str] = set()
        nombre_notes: list[str] = []
        for ev in direct:
            val, note = normalize_nombre(ev.literal, rules)
            nombre_notes.append(note)
            if val:
                nombre_candidates.add(val)
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="nombre",
                        message=f"No se pudo normalizar el nombre '{ev.literal}' ({note}).",
                        rule_ref="SPEC-TYPE-01",
                    )
                )
        if not nombre_candidates and raw_comp.span_verified:
            # Fallback determinista al span verificado del componente
            val, note = normalize_nombre(raw_comp.component_span, rules)
            if val:
                nombre_candidates.add(val)
                nombre_notes.append(f"fallback_span:{note}")
        if len(nombre_candidates) == 1:
            nombre_val = next(iter(nombre_candidates))
        elif len(nombre_candidates) > 1:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                    attribute="nombre",
                    message=f"Tipos contradictorios para el mismo componente: {sorted(nombre_candidates)}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        traces.append(
            TraceStep(
                attribute="nombre",
                raw_literals=[e.literal for e in direct] or [raw_comp.component_span],
                evidence_verified=bool(direct) and not unver,
                rule_or_policy="; ".join(nombre_notes) or "SPEC-TYPE-01",
                normalized_value=nombre_val,
            )
        )

        # --- 2. MATERIAL ---
        direct, ambig, unver = _filter_evidences_for_component(
            raw_comp.attributes.get("material", []),
            extraction.row_level_attributes.get("material", []),
            is_single,
        )
        comp_evidences["material"] = direct + ambig + unver
        material_val: Optional[str] = None
        material_notes: list[str] = []
        material_candidates: set[str] = set()
        if unver:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="material",
                    message=f"Evidencia de material no verificada: {[e.literal for e in unver]}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        for ev in direct:
            val, note = normalize_material(ev.literal, rules)
            material_notes.append(note)
            if val:
                material_candidates.add(val)
            elif note.startswith("rejected_quality_or_standard_as_material"):
                # Ignorar falsos positivos de columna MATERIAL que eran calidad/norma,
                # registrando el descarte en la traza (reglas §4)
                material_notes.append("descartado_no_es_material")
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="material",
                        message=f"Literal de material no reconocible: '{ev.literal}'.",
                        rule_ref="SPEC-MAT-01",
                    )
                )
        if len(material_candidates) == 1:
            material_val = next(iter(material_candidates))
        elif len(material_candidates) > 1:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                    attribute="material",
                    message=f"Materiales contradictorios: {sorted(material_candidates)}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        elif not material_candidates and ambig:
            # Solo bloquear por ámbito ambiguo si el candidato ambiguo es realmente un material metálico
            valid_ambig_mats = [
                ev for ev in ambig if normalize_material(ev.literal, rules)[0] is not None
            ]
            if valid_ambig_mats:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.AMBIGUOUS_SCOPE,
                        attribute="material",
                        message=(
                            "Material explícito con ámbito global/ambiguo en set: "
                            f"{[e.literal for e in valid_ambig_mats]}."
                        ),
                        rule_ref="SPEC-SET-01",
                    )
                )
        traces.append(
            TraceStep(
                attribute="material",
                raw_literals=[e.literal for e in direct + ambig],
                evidence_verified=(not unver) if (direct or ambig) else None,
                rule_or_policy="; ".join(material_notes) or "SPEC-MAT-01 (ausente)",
                normalized_value=material_val,
            )
        )

        # --- 3. CALIDAD ---
        direct, ambig, unver = _filter_evidences_for_component(
            raw_comp.attributes.get("calidad", []),
            extraction.row_level_attributes.get("calidad", []),
            is_single,
        )
        comp_evidences["calidad"] = direct + ambig + unver
        calidad_val: Optional[str] = None
        calidad_orig: Optional[str] = None
        grupo_calidad: Optional[str] = None
        calidad_notes: list[str] = []

        if unver:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="calidad",
                    message=f"Evidencia de calidad no verificada: {[e.literal for e in unver]}.",
                    rule_ref="GATE-EVID-01",
                )
            )

        # Deduplicar candidatos directos equivalentes (ej. '8.8' en DESCRIPCION y en MATERIAL para fila individual)
        direct_parsed: list[tuple[str, Optional[str], str, str]] = []
        for ev in direct:
            q_val, q_grp, q_note = normalize_calidad(ev.literal, rules, full_source_context)
            calidad_notes.append(q_note)
            if q_val is not None:
                direct_parsed.append((q_val, q_grp, ev.literal, q_note))
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="calidad",
                        message=f"Token dudoso o no marcado como calidad: '{ev.literal}'.",
                        rule_ref="SPEC-QUAL-01",
                    )
                )

        if direct_parsed:
            # Comprobar si todos pertenecen al mismo grupo o mismo grado externo
            identities = {grp if grp is not None else val for val, grp, _, _ in direct_parsed}
            if len(identities) == 1:
                calidad_val, grupo_calidad, calidad_orig, _ = direct_parsed[0]
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                        attribute="calidad",
                        message=(
                            "Calidades contradictorias asignadas al mismo componente: "
                            f"{[p[2] for p in direct_parsed]}."
                        ),
                        rule_ref="GATE-EVID-01",
                    )
                )
        elif ambig:
            # En un set (>1 componente), si solo hay calidad de ámbito global/ambiguo:
            # NO asignar automáticamente (SPEC-SET-01 / SPEC-QUAL-01). Comprobar si al menos uno es calidad válida.
            valid_ambig_q = [
                ev
                for ev in ambig
                if normalize_calidad(ev.literal, rules, full_source_context)[0] is not None
            ]
            if valid_ambig_q:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.AMBIGUOUS_SCOPE,
                        attribute="calidad",
                        message=(
                            "Calidad detectada con ámbito global/ambiguo en set; "
                            "no se propaga ni asigna automáticamente: "
                            f"{[e.literal for e in valid_ambig_q]}."
                        ),
                        rule_ref="SPEC-SET-01 / SPEC-QUAL-01",
                    )
                )

        traces.append(
            TraceStep(
                attribute="calidad",
                raw_literals=[e.literal for e in direct + ambig],
                evidence_verified=(not unver) if (direct or ambig) else None,
                rule_or_policy="; ".join(calidad_notes) or "SPEC-QUAL-01",
                normalized_value=(
                    f"{calidad_val} ({grupo_calidad})"
                    if calidad_val and grupo_calidad
                    else calidad_val
                ),
            )
        )

        # --- 4. NORMA ---
        direct, ambig, unver = _filter_evidences_for_component(
            raw_comp.attributes.get("norma", []),
            extraction.row_level_attributes.get("norma", []),
            is_single,
        )
        comp_evidences["norma"] = direct + ambig + unver
        norma_val: Optional[str] = None
        norma_orig: Optional[str] = None
        norma_notes: list[str] = []

        if unver:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="norma",
                    message=f"Evidencia de norma no verificada: {[e.literal for e in unver]}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        norma_parsed: list[tuple[str, str]] = []
        for ev in direct:
            n_val, n_note = normalize_norma(ev.literal, rules)
            norma_notes.append(n_note)
            if n_val is not None:
                norma_parsed.append((n_val, ev.literal))
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="norma",
                        message=f"Formato de norma no reconocido: '{ev.literal}'.",
                        rule_ref="SPEC-STD-01",
                    )
                )
        if norma_parsed:
            unique_normas = {n for n, _ in norma_parsed}
            if len(unique_normas) == 1:
                norma_val, norma_orig = norma_parsed[0]
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                        attribute="norma",
                        message=f"Normas contradictorias en el componente: {sorted(unique_normas)}.",
                        rule_ref="GATE-EVID-01",
                    )
                )
        elif ambig:
            valid_ambig_normas = [
                ev for ev in ambig if normalize_norma(ev.literal, rules)[0] is not None
            ]
            if valid_ambig_normas:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.AMBIGUOUS_SCOPE,
                        attribute="norma",
                        message=(
                            "Norma con ámbito global/ambiguo en set; no se propaga automáticamente: "
                            f"{[e.literal for e in valid_ambig_normas]}."
                        ),
                        rule_ref="SPEC-SET-01 / SPEC-STD-01",
                    )
                )
        traces.append(
            TraceStep(
                attribute="norma",
                raw_literals=[e.literal for e in direct + ambig],
                evidence_verified=(not unver) if (direct or ambig) else None,
                rule_or_policy="; ".join(norma_notes) or "SPEC-STD-01",
                normalized_value=norma_val,
            )
        )

        # --- 5. ACABADO ---
        direct, ambig, unver = _filter_evidences_for_component(
            raw_comp.attributes.get("acabado", []),
            extraction.row_level_attributes.get("acabado", []),
            is_single,
        )
        comp_evidences["acabado"] = direct + ambig + unver
        acabado_val: Optional[str] = None
        acabado_notes: list[str] = []

        if unver:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="acabado",
                    message=f"Evidencia de acabado no verificada: {[e.literal for e in unver]}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        acabado_parsed: set[str] = set()
        for ev in direct:
            a_val, a_note = normalize_acabado(ev.literal, rules)
            acabado_notes.append(a_note)
            if a_val is not None:
                acabado_parsed.add(a_val)
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="acabado",
                        message=f"Acabado no reconocible en catálogo oficial: '{ev.literal}'.",
                        rule_ref="SPEC-FIN-01",
                    )
                )
        omitted_finish_detected = False
        if len(acabado_parsed) == 1:
            candidate_acabado = next(iter(acabado_parsed))
            # Aplicar también comprobación de acabados no reclamados cuando ya se extrajo otro acabado
            # (p. ej. 'zincado PTFE' donde solo se extrajo 'zincado')
            unclaimed_span = _find_unclaimed_span_finishes(raw_comp.component_span, direct, rules)
            extra_mentions: list[str] = []
            for m_val in unclaimed_span:
                if normalize_acabado(m_val, rules)[0] != candidate_acabado:
                    extra_mentions.append(m_val)
            for col, m_val in unclaimed_row_finishes:
                if normalize_acabado(m_val, rules)[0] != candidate_acabado:
                    extra_mentions.append(f"{col}:{m_val}")
            extra_mentions = sorted(set(extra_mentions))
            if extra_mentions:
                omitted_finish_detected = True
                acabado_val = None
                acabado_notes.append(f"partial_finish_extraction({extra_mentions})")
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="acabado",
                        message=(
                            "Recubrimiento/acabado adicional presente en origen no extraído "
                            f"({extra_mentions}) junto a '{candidate_acabado}'; especificación incompleta."
                        ),
                        rule_ref="SPEC-FIN-01 / GATE-EVID-01",
                    )
                )
            else:
                acabado_val = candidate_acabado
        elif len(acabado_parsed) > 1:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                    attribute="acabado",
                    message=f"Acabados contradictorios en el componente: {sorted(acabado_parsed)}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        elif not direct and ambig:
            # Política §4: Acabado global en set -> no propagar y bloquear componentes afectados
            acabado_policy = policies.get("acabado_global_en_set", {})
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.AMBIGUOUS_SCOPE,
                    attribute="acabado",
                    message=(
                        "Acabado global/ambiguo en set "
                        f"({[e.literal for e in ambig]}): no se propaga ni se asume sin acabado."
                    ),
                    policy_id="acabado_global_en_set",
                    rule_ref="SPEC-FIN-01 / POL-FIN-SET",
                )
            )
            acabado_val = None
            acabado_notes.append(f"policy.acabado_global_en_set({acabado_policy.get('action')})")
        elif not direct and not ambig and not unver:
            # Verificar que no existan menciones de acabado omitidas en el span del componente ni en la fila
            span_finishes = [m_val for _, _, m_val in detect_finish_mentions(raw_comp.component_span, rules)]
            row_finishes = [f"{col}:{m_val}" for col, m_val in unclaimed_row_finishes]
            omitted_mentions = sorted(set(span_finishes + row_finishes))
            if omitted_mentions:
                omitted_finish_detected = True
                acabado_val = None
                acabado_notes.append(f"omitted_finish_detected({omitted_mentions})")
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="acabado",
                        message=(
                            "Posible acabado/recubrimiento presente en origen no extraído "
                            f"({omitted_mentions}); no se asume sin acabado."
                        ),
                        rule_ref="SPEC-FIN-01 / GATE-EVID-01",
                    )
                )
            else:
                # Ausencia real verificada = vacío válido ("")
                acabado_val = ""
                acabado_notes.append("SPEC-FIN-01 (ausencia real = vacío válido)")

        traces.append(
            TraceStep(
                attribute="acabado",
                raw_literals=[e.literal for e in direct + ambig],
                evidence_verified=(not unver and not omitted_finish_detected),
                rule_or_policy="; ".join(acabado_notes) or "SPEC-FIN-01",
                normalized_value=acabado_val,
            )
        )

        # --- 6. MEDIDA (paso 1: explícita por componente) ---
        direct_med, ambig_med, unver_med = _filter_evidences_for_component(
            raw_comp.attributes.get("medida", []),
            extraction.row_level_attributes.get("medida", []),
            is_single,
        )
        comp_evidences["medida"] = direct_med + ambig_med + unver_med
        medida_val: Optional[str] = None
        medida_notes: list[str] = []
        if unver_med:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                    attribute="medida",
                    message=f"Evidencia de medida no verificada: {[e.literal for e in unver_med]}.",
                    rule_ref="GATE-EVID-01",
                )
            )
        medida_parsed: set[str] = set()
        for ev in direct_med:
            m_diam, m_len, m_lunit, m_fmt = parse_medida_literal(ev.literal)
            medida_notes.append(f"{m_fmt}:{ev.literal}->{m_diam}")
            if m_diam is not None:
                medida_parsed.add(m_diam)
                if m_len is not None:
                    embedded_lengths.setdefault(idx, []).append((m_len, m_lunit, m_fmt))
            else:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="medida",
                        message=f"Formato de medida no reconocible: '{ev.literal}'.",
                        rule_ref="SPEC-DIM-01",
                    )
                )
        if len(medida_parsed) == 1:
            medida_val = next(iter(medida_parsed))
            explicit_medida_indices.append(idx)
        elif len(medida_parsed) > 1:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                    attribute="medida",
                    message=f"Medidas contradictorias en el componente: {sorted(medida_parsed)}.",
                    rule_ref="GATE-EVID-01",
                )
            )

        traces.append(
            TraceStep(
                attribute="medida",
                raw_literals=[e.literal for e in direct_med + ambig_med],
                evidence_verified=(not unver_med) if (direct_med or ambig_med) else None,
                rule_or_policy="; ".join(medida_notes) or "SPEC-DIM-01",
                normalized_value=medida_val,
            )
        )

        # --- 7. LONGITUD ---
        direct_len, ambig_len, unver_len = _filter_evidences_for_component(
            raw_comp.attributes.get("longitud", []),
            extraction.row_level_attributes.get("longitud", []),
            is_single,
        )
        comp_evidences["longitud"] = direct_len + ambig_len + unver_len
        not_applicable_types = set(rules["longitud"]["not_applicable_for"])
        longitud_val: Optional[str] = None
        unidad_longitud: Optional[str] = None
        len_notes: list[str] = []

        if nombre_val in not_applicable_types:
            # Tuercas y arandelas: N/A (ignorar MEDIDA de fila que corresponde al tornillo del set)
            longitud_val = "N/A"
            unidad_longitud = None
            len_notes.append("SPEC-LEN-01 (longitud N/A para tuerca/arandela)")
        else:
            if unver_len:
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="longitud",
                        message=f"Evidencia de longitud no verificada: {[e.literal for e in unver_len]}.",
                        rule_ref="GATE-EVID-01",
                    )
                )
            len_candidates: list[tuple[str, Optional[str], str]] = []
            for ev in direct_len:
                lv, lu, lfmt = parse_longitud_literal(ev.literal)
                len_notes.append(f"{lfmt}:{ev.literal}->{lv}{lu or ''}")
                if lv is not None:
                    len_candidates.append((lv, lu, lfmt))
                else:
                    reasons.append(
                        ReviewReason(
                            code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                            attribute="longitud",
                            message=f"No se pudo interpretar la longitud '{ev.literal}'.",
                            rule_ref="SPEC-LEN-01",
                        )
                    )

            # Incorporar TODAS las longitudes embebidas en las medidas directas del componente (detecta conflictos)
            for elv, elu, efmt in embedded_lengths.get(idx, []):
                if elv is not None:
                    len_candidates.append((elv, elu, efmt))
                    len_notes.append(f"embedded_{efmt}:{elv}{elu or ''}")

            # Si es el único componente aplicable a longitud en el set y la columna MEDIDA trae MxL o pulgadas X L
            if not len_candidates and ambig_len:
                applicable_count = sum(
                    1
                    for rc in extraction.components
                    if normalize_nombre(
                        (rc.attributes.get("nombre") or [None])[0].literal
                        if rc.attributes.get("nombre")
                        else rc.component_span,
                        rules,
                    )[0]
                    not in not_applicable_types
                )
                if applicable_count == 1:
                    for ev in ambig_len:
                        lv, lu, lfmt = parse_longitud_literal(ev.literal)
                        if lv is not None:
                            len_candidates.append((lv, lu, f"row_single_applicable:{lfmt}"))
                            len_notes.append(f"row_single_applicable:{ev.literal}")

            if len_candidates:
                unique_vals = {lv for lv, _, _ in len_candidates}
                if len(unique_vals) > 1:
                    reasons.append(
                        ReviewReason(
                            code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                            attribute="longitud",
                            message=f"Longitudes contradictorias: {sorted(unique_vals)}.",
                            rule_ref="GATE-EVID-01",
                        )
                    )
                else:
                    candidate_len = next(iter(unique_vals))
                    explicit_units = {lu for _, lu, _ in len_candidates if lu is not None}
                    if len(explicit_units) > 1:
                        longitud_val = None
                        unidad_longitud = None
                        reasons.append(
                            ReviewReason(
                                code=ReviewReasonCode.CONFLICTING_EVIDENCE,
                                attribute="longitud",
                                message=f"Unidades de longitud contradictorias: {sorted(explicit_units)}.",
                                rule_ref="GATE-EVID-01",
                            )
                        )
                    elif len(explicit_units) == 1:
                        longitud_val = candidate_len
                        unidad_longitud = next(iter(explicit_units))
                    else:
                        longitud_val = candidate_len
                        # Longitud sin unidad explícita -> aplicar políticas §4
                        is_metric_comp = bool(medida_val and medida_val.startswith("M"))
                        is_imperial_comp = bool(medida_val and medida_val.endswith('"'))
                        has_mxl_source = bool(
                            is_metric_comp
                            and medida_val is not None
                            and (
                                _has_unitless_metric_mxl_in_text(
                                    row.descripcion, medida_val, longitud_val
                                )
                                or _has_unitless_metric_mxl_in_text(
                                    row.medida_col, medida_val, longitud_val
                                )
                            )
                        )
                        if is_metric_comp and has_mxl_source:
                            metric_pol = policies.get("longitud_sin_unidad_metrica", {})
                            if metric_pol.get("action") == "assume_mm":
                                unidad_longitud = "mm"
                                len_notes.append(
                                    "policy.longitud_sin_unidad_metrica(assume_mm, propuesta)"
                                )
                            else:
                                reasons.append(
                                    ReviewReason(
                                        code=ReviewReasonCode.POLICY_UNDEFINED,
                                        attribute="longitud",
                                        message="Longitud métrica sin unidad explícita.",
                                        policy_id="longitud_sin_unidad_metrica",
                                    )
                                )
                        elif is_imperial_comp:
                            reasons.append(
                                ReviewReason(
                                    code=ReviewReasonCode.POLICY_UNDEFINED,
                                    attribute="longitud",
                                    message=(
                                        f"Longitud '{longitud_val}' sin unidad explícita en componente "
                                        f"en pulgadas ({medida_val}); requiere confirmación de unidad."
                                    ),
                                    policy_id="longitud_sin_unidad_pulgadas",
                                    rule_ref="POL-LEN-UNIT",
                                )
                            )
                        else:
                            reasons.append(
                                ReviewReason(
                                    code=ReviewReasonCode.POLICY_UNDEFINED,
                                    attribute="longitud",
                                    message=f"Longitud '{longitud_val}' sin unidad explícita.",
                                    policy_id="longitud_sin_unidad_pulgadas",
                                )
                            )

        traces.append(
            TraceStep(
                attribute="longitud",
                raw_literals=[e.literal for e in direct_len + ambig_len],
                evidence_verified=(not unver_len) if (direct_len or ambig_len) else None,
                rule_or_policy="; ".join(len_notes) or "SPEC-LEN-01",
                normalized_value=(
                    f"{longitud_val} {unidad_longitud}".strip()
                    if longitud_val and unidad_longitud
                    else longitud_val
                ),
            )
        )

        # --- CANTIDADES Y MULTIPLICIDAD ---
        multiplicador: Optional[float] = None
        cantidad_final: Optional[float] = None
        qty_note = ""

        if row.ingestion_errors:
            reasons.append(
                ReviewReason(
                    code=ReviewReasonCode.INVALID_QUANTITY,
                    attribute="cantidad_final",
                    message="; ".join(row.ingestion_errors),
                    rule_ref="GATE-ING-01",
                )
            )

        if raw_comp.multiplicity_literal:
            if (
                raw_comp.multiplicity_evidence is None
                or raw_comp.multiplicity_evidence.verified is not True
            ):
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.EXTRACTION_UNCERTAIN,
                        attribute="cantidad_final",
                        message=(
                            "Multiplicidad no verificada o no ligada al componente en origen: "
                            f"'{raw_comp.multiplicity_literal}'."
                        ),
                        rule_ref="GATE-EVID-01",
                    )
                )
            else:
                mult_val, m_note = parse_multiplicity_literal(raw_comp.multiplicity_literal)
                qty_note = m_note
                if mult_val is not None:
                    multiplicador = mult_val
                else:
                    reasons.append(
                        ReviewReason(
                            code=ReviewReasonCode.INVALID_QUANTITY,
                            attribute="cantidad_final",
                            message=f"Multiplicidad no válida: '{raw_comp.multiplicity_literal}' ({m_note}).",
                            rule_ref="GATE-QTY-01",
                        )
                    )
        else:
            primary_count = sum(1 for c in extraction.components if c.role == "primary")
            if is_single or (raw_comp.role == "primary" and primary_count == 1):
                multiplicador = 1.0
                qty_note = "policy.multiplicidad_principal_por_defecto(1)"
            else:
                # Secundario sin multiplicidad explícita -> política §4
                multiplicador = None
                qty_note = "policy.multiplicidad_secundaria_ausente(review)"
                reasons.append(
                    ReviewReason(
                        code=ReviewReasonCode.POLICY_UNDEFINED,
                        attribute="cantidad_final",
                        message=(
                            "Componente secundario sin multiplicidad explícita en el MTO; "
                            "cantidad final nula hasta confirmación."
                        ),
                        policy_id="multiplicidad_secundaria_ausente",
                        rule_ref="POL-MULT-SEC",
                    )
                )

        if (
            not row.ingestion_errors
            and row.quantity is not None
            and math.isfinite(row.quantity)
            and row.quantity > 0
            and row.unit is not None
            and multiplicador is not None
            and math.isfinite(multiplicador)
            and multiplicador > 0
        ):
            calc_qty = row.quantity * multiplicador
            if math.isfinite(calc_qty) and calc_qty > 0:
                cantidad_final = calc_qty

        traces.append(
            TraceStep(
                attribute="cantidad_final",
                raw_literals=(
                    [raw_comp.multiplicity_literal] if raw_comp.multiplicity_literal else []
                ),
                evidence_verified=(
                    bool(
                        raw_comp.multiplicity_evidence is not None
                        and raw_comp.multiplicity_evidence.verified is True
                    )
                    if raw_comp.multiplicity_literal
                    else True
                ),
                rule_or_policy=qty_note or "GATE-QTY-01",
                normalized_value=(
                    f"{cantidad_final:g} {row.unit or ''}".strip()
                    if cantidad_final is not None
                    else None
                ),
            )
        )

        normalized_list.append(
            NormalizedComponent(
                source_id=row.source_id,
                component_id=raw_comp.component_id,
                row_index=row.row_index,
                component_index=idx,
                sheet=row.sheet,
                row_number=row.row_number,
                item=row.item,
                role=raw_comp.role,
                component_span=raw_comp.component_span,
                nombre=nombre_val,
                material=material_val,
                calidad=calidad_val,
                calidad_original=calidad_orig,
                grupo_calidad=grupo_calidad,
                medida=medida_val,
                longitud=longitud_val,
                unidad_longitud=unidad_longitud,
                norma=norma_val,
                norma_original=norma_orig,
                acabado=acabado_val,
                multiplicador=multiplicador,
                cantidad_original=row.quantity,
                cantidad_final=cantidad_final,
                unidad=row.unit,
                review_reasons=reasons,
                trace=traces,
                evidences=comp_evidences,
                policy_version=policy_version,
                rules_version=rules_version,
            )
        )

    # --- PASO 2 DE MEDIDA: Extrapolación controlada dentro del set (SPEC-SET-01) ---
    # Extrapolar EXCLUSIVAMENTE cuando exactamente UN componente del set tiene medida explícita.
    if len(normalized_list) > 1:
        missing_med_indices = [
            i for i, c in enumerate(normalized_list) if c.medida is None
        ]
        if missing_med_indices:
            if len(explicit_medida_indices) == 1:
                src_idx = explicit_medida_indices[0]
                src_comp = normalized_list[src_idx]
                extrapolated_med = src_comp.medida
                for target_idx in missing_med_indices:
                    target = normalized_list[target_idx]
                    target.medida = extrapolated_med
                    # Actualizar traza de medida
                    for step in target.trace:
                        if step.attribute == "medida":
                            step.rule_or_policy = (
                                f"SPEC-SET-01 (extrapolada desde {src_comp.component_id})"
                            )
                            step.normalized_value = extrapolated_med
                            step.note = f"Única fuente de medida en el set: {extrapolated_med}"
                            break
            elif len(explicit_medida_indices) > 1:
                # Varias fuentes explícitas y otro componente sin medida -> NO extender regla (SPEC-SET-01)
                for target_idx in missing_med_indices:
                    normalized_list[target_idx].review_reasons.append(
                        ReviewReason(
                            code=ReviewReasonCode.POLICY_UNDEFINED,
                            attribute="medida",
                            message=(
                                "Existen varias fuentes de medida en el set y este componente "
                                "no tiene medida explícita; no se extrapola sin política aprobada."
                            ),
                            rule_ref="SPEC-SET-01 (extrapolación de fuente única)",
                        )
                    )
            else:
                # Ningún componente tiene medida local, pero puede existir medida global en fila
                row_med_evs = extraction.row_level_attributes.get("medida", [])
                if row_med_evs:
                    for target_idx in missing_med_indices:
                        normalized_list[target_idx].review_reasons.append(
                            ReviewReason(
                                code=ReviewReasonCode.AMBIGUOUS_SCOPE,
                                attribute="medida",
                                message=(
                                    "Medida presente solo a nivel de fila en un set sin asignación "
                                    f"a un componente concreto: {[e.literal for e in row_med_evs]}."
                                ),
                                rule_ref="GATE-QTY-01",
                            )
                        )

    return normalized_list
