# MTO Intelligence · Motor de Normalización de Tornillería Industrial

> **[Read in English](README.md)** · **Python 3.11+ · Anthropic Structured Outputs · Policy Gate Determinista · Interfaz Streamlit**

**MTO Intelligence** es un prototipo de extremo a extremo diseñado para equipos de compras en proyectos EPC (ingeniería, compras y construcción). Ingiere hojas Excel MTO de tornillería en bruto, descompone conjuntos (*sets*) en líneas comprables individuales, extrae y normaliza 7 atributos técnicos, aplica un Policy Gate auditable (`RESUELTA` frente a `REVISION_MANUAL`) y ofrece una interfaz de revisión humana con exportación segura a Excel.

---

## Problema que resuelve

En proyectos EPC, los MTO de ingeniería llegan con columnas desplazadas, prosa bilingüe (español/inglés), abreviaturas inconsistentes y conjuntos completos descritos en una sola fila (p. ej. *espárrago + 2 tuercas hexagonales + 2 arandelas*). Antes de emitir solicitudes de oferta (RFQ), compras dedica unos ~90 segundos por fila limpia en separar conjuntos y normalizar normas sobre libros de hasta 20.000 filas y 25 revisiones.

El coste de error es fuertemente asimétrico:
- **Aprobación errónea (material, calidad o cantidad equivocada):** 3–8 semanas de retraso en obra y retrabajo.
- **Revisión manual innecesaria:** reduce el ahorro operativo y congestiona la cola de compras.

MTO Intelligence aborda este reto con una **arquitectura híbrida de un único agente**: un solo LLM con salida estructurada extrae literales exactos y su ámbito, mientras que todas las equivalencias técnicas, extrapolaciones de medida, cálculos de cantidad y decisiones de aprobación se ejecutan de forma 100% determinista en Python.

---

## Arquitectura

```mermaid
flowchart TD
    A["Excel MTO (.xlsx)"] --> B["src/ingestion.py<br/>Detección de cabecera y validación de unidades"]
    B --> C["src/extraction.py<br/>Único agente LLM (Anthropic Structured Outputs)"]
    C --> D["src/evidence.py<br/>Verificación literal, offsets y conteo de menciones"]
    D --> E["src/normalization.py<br/>rules.yaml (DIN/ISO/EN/ASTM) y cantidades"]
    E --> F["src/validation.py<br/>Policy Gate determinista (policy.yaml)"]
    F -->|Cumple todos los controles| G["RESUELTA"]
    F -->|Dato ausente / ambigüedad / política| H["REVISION_MANUAL"]
    G --> I["app.py · Interfaz Compras y src/export.py"]
    H --> I
    I -->|Edición humana + auditoría| F
    F --> K["Snapshot automático inmutable (.json)"]
    K --> L["src/evaluation.py · Evaluador 1:1 contra Ground Truth"]
```

- **Sin *confidence scores* inventados:** una línea pasa a `RESUELTA` únicamente si supera el 100% de las reglas de catálogo y políticas versionadas.
- **Adaptador desacoplado de proveedor:** el protocolo `Extractor` aísla las llamadas al SDK de Anthropic en `AnthropicExtractor`, permitiendo cambiar modelo o proveedor vía `.env` sin tocar las reglas de negocio.
- **Documentación detallada:** consulta [docs/architecture.md](docs/architecture.md).

---

## Capacidades principales

- **Ingesta resiliente de Excel (`src/ingestion.py`):** detecta cabeceras desplazadas mediante alias normalizados (sin posiciones fijas), conserva celdas originales y orden de origen, asigna un `source_id` estable independiente de `ITEM` y bloquea conversiones de unidades físicas no autorizadas (`kg`, `m`).
- **Descomposición de sets y normalización de 7 atributos (`config/rules.yaml`, `src/normalization.py`):**
  - `Nombre` (5 valores canónicos: `TORNILLO`, `TUERCA`, `ARANDELA`, `VARILLA ROSCADA`, `ESPARRAGO`).
  - `Material` (solo metal base explícito; rechaza de forma determinista calidades o normas escritas en la columna `MATERIAL`).
  - `Calidad` (14 grupos de equivalencia `G1–G14`, restricción exclusiva de `8`/`10` a tuercas y conservación de grados ASTM marcados como `B7`/`2H`).
  - `Medida` (métrica `M` y pulgadas `"` sin conversión cruzada; extrapolación estricta dentro de sets únicamente cuando existe una sola fuente).
  - `Longitud` (valor numérico y unidad separados; `N/A` en tuercas y arandelas).
  - `Norma` (25 equivalencias `DIN → ISO/EN` incluyendo `DIN 934 → ISO 4032`, `DIN 125 → ISO 7089`, `DIN 6923 → EN 1661`; conservación de normas DIN no listadas como `DIN 975`).
  - `Acabado` (7 acabados oficiales; la ausencia real verificada `""` es válida y no bloquea, diferenciada de un acabado global de ámbito ambiguo).
- **Interfaz para el comprador (`app.py`):** aplicación Streamlit en español con 3 pestañas (`Procesamiento`, `Materiales y revisión`, `Evaluación`) que muestra todas las celdas originales, componentes hermanos del set, evidencia literal por atributo, traza completa y edición con revalidación en vivo preservando el snapshot automático intacto.
- **Exportación XLSX segura (`src/export.py`):** 4 hojas separadas (`Resueltas`, `Revision_manual`, `Incidencias`, `Traza`) con avisos de set incompleto, trazabilidad de versiones (`policy_version`/`rules_version`) y neutralización de inyección de fórmulas (`=`, `+`, `-`, `@`).
- **Evaluación independiente y benchmark con guarda de presupuesto (`src/evaluation.py`, `scripts/benchmark.py`):** alineación óptima 1:1 por fila independiente del orden, numeradores/denominadores exactos (`N/A` en denominador cero), desglose por atributo, cálculo real de coste en EUR por tokens y extrapolación para CFO.

---

## Resultados medidos (`claude-haiku-5-5`, política `v0.1.0-provisional`)

Mediciones reales contra la API de Anthropic (`2026-12-09`, `thinking={"type": "disabled"}`, `max_tokens=4096`, sin caché de resultados, tarifas fechadas en `config/pricing.yaml` y tipo de cambio de referencia BCE `1 EUR = 1,0846 USD` del `2026-12-08`):

| Ejecución | Filas / Comp. | KPI automatización filas | Precisión aprobación | Tasa error crítico | Alineación 1:1 | Cantidades correctas | Coste est. inferencia / fila | Throughput |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Suite funcional sintética** (`functional_rows.xlsx`)* | 8 / 9 | **87,50%** (7/8) | **100,00%** (8/8) | **0,00%** (0/8) | 100,00% (9/9) | 100,00% (9/9) | `0,000620 €` | 69,06 filas/min (`c=5`) |
| **Benchmark sintético de 1.000 filas** (sin caché) | 1.000 / 1.661 | `N/A` *(throughput)* | `N/A` *(throughput)* | `N/A` | 100,0% éxito API (0 fallos, 0 reintentos) | — | **`0,000713 €`** | **174,51 filas/min** (`343,82 s`, `c=10`) |

*\*La 8.ª fila de `functional_rows.xlsx` es un caso de control negativo intencional (`RULE_VIOLATION`: calidad `8` en un tornillo), correctamente bloqueada en `REVISION_MANUAL`. Los 7 atributos normalizados alcanzaron 100,00% (9/9) de exactitud.*

**Extrapolación de coste de inferencia para CFO** (20.000 filas/MTO × 25 revisiones = 500.000 filas potenciales; 15–25% tornillería = 75.000–125.000 filas):
- **75.000 filas (15%):** `53,48 €`
- **100.000 filas (20%):** `71,30 €` *(frente a 2.500 horas manuales teóricas a 90 s/fila limpia; 1.750 horas brutas teóricas al 70% de automatización)*
- **125.000 filas (25%):** `89,12 €`
- *Nota de alcance: corresponde exclusivamente a coste estimado de inferencia LLM (excluye infraestructura y revisión humana); no representa ahorro neto realizado.*

---

## Instalación rápida

Requiere **Python 3.11+** (probado en Python 3.12).

### 1. Crear entorno virtual e instalar dependencias

**Windows (PowerShell):**
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configurar variables de entorno

Copia `.env.example` a `.env` y añade tu clave de Anthropic:
```dotenv
MTO_LLM_PROVIDER=anthropic
MTO_LLM_MODEL=claude-haiku-5-5
ANTHROPIC_API_KEY=sk-ant-...
MTO_CONCURRENCY=5
MTO_TIMEOUT_S=45
MTO_MAX_RETRIES=2
MTO_MAX_TOKENS=4096
MTO_THINKING_MODE=disabled
```

---

## Comandos principales

```bash
# 1. Suite de tests unitarios y smoke test de UI sin red (0 coste API — 164 tests)
python -m pytest -q

# 2. Tests de integración en vivo contra Anthropic (requiere clave en .env)
python -m pytest -q -m integration

# 3. Arrancar la interfaz local para el comprador (Streamlit)
streamlit run app.py

# 4. Ejecutar evaluación independiente (en vivo o sobre un snapshot guardado)
python -m scripts.evaluate \
  --input data/synthetic/functional_rows.xlsx \
  --ground-truth data/synthetic/functional_ground_truth.json

python -m scripts.evaluate \
  --snapshot runs/<run_id>/automatic_snapshot.json \
  --ground-truth data/synthetic/functional_ground_truth.json

# 5. Ejecutar benchmark reproducible de 1.000 filas con tope de presupuesto
python -m scripts.benchmark --rows 1000 --concurrency 10 --max-budget-usd 4.50
```

---

## Estructura del repositorio

```text
mto-intelligence/
  app.py                          # Interfaz Streamlit de 3 pestañas para compras
  pyproject.toml                  # Metadatos del proyecto, configuración de pytest y ruff
  requirements.txt                # Dependencias de ejecución y pruebas
  .github/workflows/ci.yml        # CI automático sin red (Python 3.11 y 3.12)
  src/
    schemas.py                    # Contratos Pydantic v2 (entrada, LLM, normalizado, auditoría)
    config_loader.py              # Carga de YAML, entorno y estimación de coste por tokens
    ingestion.py                  # Detección de cabecera por alias, orden y validación física
    extraction.py                 # Protocolo Extractor, AnthropicExtractor y FakeExtractor
    evidence.py                   # Verificación literal, offsets y contraste de menciones
    normalization.py              # Motor determinista, extrapolación de medida y cantidades
    validation.py                 # Policy Gate y revalidación tras edición humana
    pipeline.py                   # Orquestador, snapshots inmutables y log JSONL de auditoría
    evaluation.py                 # Alineación 1:1 por fila y métricas completas de evaluación
    export.py                     # Exportación XLSX en 4 hojas con escape anti-fórmulas
  config/
    rules.yaml                    # Tablas canónicas de especificación de tornillería (v1.0.0)
    policy.yaml                   # Políticas versionadas de gobernanza (v0.1.0-provisional)
    pricing.yaml                  # Tarifas fechadas de Anthropic y tipo de cambio BCE
  data/
    synthetic/                    # Fixtures reproducibles de demo (functional_rows.xlsx + GT)
    private/                      # Directorio local ignorado por Git para MTOs propietarios
  scripts/
    generate_synthetic.py         # Generador reproducible de datasets sintéticos y benchmark
    evaluate.py                   # CLI de evaluación contra ground truth
    benchmark.py                  # CLI de benchmark real con control de presupuesto
  tests/                          # 164 tests unitarios/UI offline + suite de integración en vivo
  docs/
    architecture.md               # Diseño del sistema, controles de seguridad y roadmap
```

---

## Gobernanza y límites del prototipo

- **Políticas provisionales:** `config/policy.yaml` (`v0.1.0-provisional`, estado `propuesta`) recoge 6 decisiones abiertas de negocio (material base ausente, norma ausente, longitudes sin unidad, acabados globales en sets, multiplicidades secundarias ausentes y coherencia de calidad en tuercas) con valores por defecto conservadores hasta aprobación formal de Compras.
- **Fuera de alcance en este prototipo:** otras familias de materiales, comparación entre revisiones MTO, selección de proveedores/emisión de RFQ, matching contra maestro ERP, autenticación, base de datos, RAG/vector DB y despliegue cloud.
- **Privacidad de datos:** `data/private/`, `.env`, `runs/` y los archivos generados de benchmark de 1.000 filas están excluidos mediante `.gitignore`. No subas nunca MTOs confidenciales ni claves API al repositorio.
