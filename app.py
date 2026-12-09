"""Interfaz local Streamlit para MTO Intelligence: normalización de tornillería.

Tres vistas en español:
1. Procesamiento: carga de XLSX, previsualización, política activa, ejecución con
   progreso real, tarjetas separando filas y componentes, y exportación XLSX.
2. Materiales y revisión: tabla filtrable, fila original completa, componentes
   hermanos del set, evidencia literal, traza, edición humana y revalidación.
3. Evaluación: métricas sobre snapshot automático contra ground truth manual,
   desglose por atributo, coste/latencia y comparación con objetivos de piloto.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import streamlit as st

from src.config_loader import (
    PROJECT_ROOT,
    get_llm_api_key,
    get_llm_model,
    load_policy,
    load_pricing,
    load_rules,
)
from src.evaluation import EvaluationReport, evaluate_run, load_ground_truth
from src.export import export_run_to_bytes
from src.extraction import AnthropicExtractor
from src.ingestion import IngestionError, IngestionResult, ingest_excel
from src.pipeline import append_human_edit_audit, run_pipeline_from_rows
from src.schemas import (
    ATTRIBUTE_NAMES,
    ComponentStatus,
    NormalizedComponent,
    ReviewReasonCode,
    RunResult,
    SourceRow,
)
from src.validation import apply_human_edit_and_revalidate, update_set_readiness

def compute_upload_fingerprint(name: str, content: bytes) -> str:
    """Devuelve una huella determinista nombre + SHA-256 del contenido binario."""
    digest = hashlib.sha256(content).hexdigest()
    return f"{name}:{digest}"


def _reset_derived_state(state: Any = None) -> None:
    target = st.session_state if state is None else state
    target["auto_run_result"] = None
    target["working_run_result"] = None
    target["last_eval_report"] = None


def _init_session_state() -> None:
    defaults: dict[str, Any] = {
        "ingestion_result": None,
        "input_name": None,
        "input_fingerprint": None,
        "last_uploaded_fingerprint": None,
        "auto_run_result": None,  # Snapshot automático inmutable en memoria
        "working_run_result": None,  # Copia editable para el comprador
        "last_eval_report": None,
    }
    for key, val in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = val


def sync_uploaded_workbook(
    state: Any,
    uploaded_name: Optional[str],
    uploaded_bytes: Optional[bytes],
    *,
    ingest_fn: Any = ingest_excel,
) -> Optional[str]:
    """Sincroniza una carga de archivo con el estado de sesión usando huella de contenido.

    Si el usuario sube un fichero con el mismo nombre pero distinto contenido, o un fichero
    inválido, reinicia ingestion_result y todo el estado derivado ANTES de ingerir.
    Devuelve el mensaje de error si la ingesta falla, o None en caso contrario.
    """
    if uploaded_name is None or uploaded_bytes is None:
        state["last_uploaded_fingerprint"] = None
        return None

    fingerprint = compute_upload_fingerprint(uploaded_name, uploaded_bytes)
    if state.get("last_uploaded_fingerprint") == fingerprint:
        return None

    state["ingestion_result"] = None
    state["input_name"] = uploaded_name
    state["input_fingerprint"] = fingerprint
    state["last_uploaded_fingerprint"] = fingerprint
    _reset_derived_state(state)
    try:
        state["ingestion_result"] = ingest_fn(uploaded_bytes)
    except (IngestionError, ValueError, OSError) as exc:
        return str(exc)
    return None


rules_cfg = load_rules()
policy_cfg = load_policy()
pricing_cfg = load_pricing()


def _origin_label(origin: str) -> str:
    return {
        "automatic": "Automático",
        "human_edit": "Edición humana",
        "human_exception": "RESUELTA (excepción manual)",
    }.get(origin, origin)


def _format_acabado_display(val: Optional[str]) -> str:
    if val is None:
        return "(ambiguo / sin confirmar)"
    if val == "":
        return "(sin acabado - válido)"
    return val


def _render_sidebar() -> tuple[str, int]:
    st.sidebar.title("MTO Intelligence")
    st.sidebar.caption("Normalización de Tornillería · Compras EPC")

    st.sidebar.subheader("Política y reglas activas")
    st.sidebar.info(
        f"**Política:** `{policy_cfg.get('policy_version')}`\n\n"
        f"**Estado:** `{policy_cfg.get('status')}` (pendiente de firma de Compras)\n\n"
        f"**Reglas:** `{rules_cfg.get('rules_version')}`"
    )
    with st.sidebar.expander("Ver las 6 políticas provisionales"):
        for pid, pdata in policy_cfg.get("policies", {}).items():
            st.markdown(f"**`{pid}`** (`{pdata.get('status')}`)")
            st.caption(f"Acción: `{pdata.get('action')}` — {pdata.get('rationale', '').strip()}")

    st.sidebar.divider()
    st.sidebar.subheader("Configuración del agente extractor")
    api_key_ok = bool(get_llm_api_key())
    if api_key_ok:
        st.sidebar.success("Clave API de Anthropic detectada en entorno / .env")
    else:
        st.sidebar.error("Sin clave API configurada (ANTHROPIC_API_KEY / ANTHROPIC_KEY)")

    available_models = list(pricing_cfg.get("models", {}).keys())
    default_model = get_llm_model()
    if default_model not in available_models:
        available_models.insert(0, default_model)
    model_id = st.sidebar.selectbox(
        "Modelo Anthropic",
        options=available_models,
        index=available_models.index(default_model),
    )
    concurrency = st.sidebar.slider("Concurrencia máxima", min_value=1, max_value=10, value=5)

    st.sidebar.divider()
    st.sidebar.caption(
        "Un único agente LLM extrae literales; equivalencias, cantidades y "
        "Policy Gate son 100% deterministas."
    )
    return model_id, concurrency


def _render_tab_procesamiento(model_id: str, concurrency: int) -> None:
    st.header("1. Procesamiento de MTO")
    st.caption(
        "Importa un archivo XLSX de tornillería. El sistema detecta la cabecera automáticamente, "
        "separa los sets en componentes individuales y aplica reglas y Policy Gate."
    )

    col_up, col_quick = st.columns([2, 1])
    with col_up:
        uploaded = st.file_uploader(
            "Cargar archivo Excel MTO (.xlsx)",
            type=["xlsx"],
            key="mto_uploader",
        )
    with col_quick:
        st.markdown("**O cargar dataset de ejemplo:**")
        synth_path = PROJECT_ROOT / "data" / "synthetic" / "functional_rows.xlsx"
        priv_path = PROJECT_ROOT / "data" / "private" / "MTO_tornilleria.xlsx"

        if st.button("Cargar ejemplo sintético (8 filas)", disabled=not synth_path.exists()):
            try:
                raw_bytes = synth_path.read_bytes()
                st.session_state.ingestion_result = None
                _reset_derived_state()
                st.session_state.ingestion_result = ingest_excel(raw_bytes)
                st.session_state.input_name = f"{synth_path.name} [SINTÉTICO]"
                st.session_state.input_fingerprint = compute_upload_fingerprint(
                    st.session_state.input_name, raw_bytes
                )
            except IngestionError as exc:
                st.error(str(exc))

        if priv_path.exists():
            if st.button("Cargar MTO local privado"):
                try:
                    raw_bytes = priv_path.read_bytes()
                    st.session_state.ingestion_result = None
                    _reset_derived_state()
                    st.session_state.ingestion_result = ingest_excel(raw_bytes)
                    st.session_state.input_name = priv_path.name
                    st.session_state.input_fingerprint = compute_upload_fingerprint(
                        priv_path.name, raw_bytes
                    )
                except IngestionError as exc:
                    st.error(str(exc))

    upload_err = sync_uploaded_workbook(
        st.session_state,
        uploaded.name if uploaded is not None else None,
        uploaded.getvalue() if uploaded is not None else None,
    )
    if upload_err is not None:
        st.error(f"Error de ingesta: {upload_err}")
        return

    ing: Optional[IngestionResult] = st.session_state.ingestion_result
    if ing is None:
        st.info("Carga un archivo `.xlsx` o selecciona uno de los ficheros de prueba para comenzar.")
        return

    st.subheader(f"Previsualización · {st.session_state.input_name}")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Hoja detectada", ing.sheet_name)
    c2.metric("Fila de cabecera", ing.header_row_number)
    c3.metric("Filas de datos", len(ing.rows))
    c4.metric("Filas vacías omitidas", ing.empty_rows_skipped)

    st.caption(
        "Columnas mapeadas: "
        + ", ".join(f"`{k}` → col {v + 1}" for k, v in ing.column_mapping.items())
    )
    for warn in ing.warnings:
        st.warning(warn)

    preview_df = pd.DataFrame(
        [
            {
                "Fila": r.row_number,
                "ITEM": r.item or "",
                "DESCRIPCION": r.descripcion,
                "MATERIAL": r.material_col,
                "MEDIDA": r.medida_col,
                "CANT.": r.quantity_raw or "",
                "UD": r.unit_raw or "",
                "Errores_Ingesta": "; ".join(r.ingestion_errors),
            }
            for r in ing.rows
        ]
    )
    st.dataframe(preview_df, use_container_width=True, height=260)

    # Botón de ejecución real
    st.divider()
    api_ok = bool(get_llm_api_key())
    run_btn = st.button(
        f"Ejecutar normalización ({model_id})",
        type="primary",
        disabled=not api_ok,
    )
    if not api_ok:
        st.warning("Configura tu clave de Anthropic en `.env` para ejecutar el agente extractor.")

    if run_btn:
        progress_bar = st.progress(0.0, text="Iniciando extracción...")
        status_placeholder = st.empty()
        row_errors: list[str] = []

        def _on_progress(done: int, total: int, row: SourceRow, res) -> None:
            pct = done / max(total, 1)
            if res.failed:
                row_errors.append(f"Fila {row.row_number} (ITEM {row.item}): {res.error_message}")
                msg = f"[{done}/{total}] Fila {row.row_number} — ERROR: {res.error_message}"
            else:
                msg = f"[{done}/{total}] Fila {row.row_number} (ITEM {row.item}) — {len(res.components)} comp."
            progress_bar.progress(pct, text=msg)
            status_placeholder.caption(msg)

        try:
            extractor = AnthropicExtractor(model_id=model_id)
            run_res = run_pipeline_from_rows(
                ing.rows,
                input_name=st.session_state.input_name or "uploaded.xlsx",
                extractor=extractor,
                rules=rules_cfg,
                policy=policy_cfg,
                pricing=pricing_cfg,
                concurrency=concurrency,
                save_snapshot=True,
                progress_callback=_on_progress,
            )
            st.session_state.auto_run_result = run_res
            st.session_state.working_run_result = run_res.model_copy(deep=True)
            st.session_state.last_eval_report = None
            progress_bar.progress(1.0, text="Ejecución finalizada.")
            if row_errors:
                st.warning(f"Completado con {len(row_errors)} fila(s) con error de extracción.")
            else:
                st.success(f"Ejecución completada (`{run_res.run_id}`). Snapshot automático guardado.")
        except Exception as exc:
            st.error(f"Error al ejecutar el pipeline: {exc}")

    # Resumen de resultados (separando explícitamente filas y componentes)
    work_run: Optional[RunResult] = st.session_state.working_run_result
    auto_run: Optional[RunResult] = st.session_state.auto_run_result
    if work_run is None or auto_run is None:
        return

    st.subheader("Resumen de la ejecución")
    auto_resolved = sum(1 for c in auto_run.components if c.status == ComponentStatus.RESUELTA)
    curr_resolved = sum(1 for c in work_run.components if c.status == ComponentStatus.RESUELTA)
    curr_review = sum(1 for c in work_run.components if c.status == ComponentStatus.REVISION_MANUAL)
    incomplete_sets = sum(
        1
        for sid in {c.source_id for c in work_run.components}
        if not all(c.set_ready for c in work_run.components if c.source_id == sid)
    )

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Filas de entrada", work_run.rows_attempted, delta=f"{work_run.rows_failed} fallidas" if work_run.rows_failed else None, delta_color="inverse")
    m2.metric("Componentes extraídos", len(work_run.components))
    m3.metric(
        "Aprobadas automático",
        auto_resolved,
        delta=f"+{curr_resolved - auto_resolved} tras edición" if curr_resolved != auto_resolved else None,
    )
    m4.metric("Pendientes revisión", curr_review)
    m5.metric("Incidencias de fila", len(work_run.row_incidents))

    cost_txt = (
        f"{work_run.cost.estimated_cost_eur:.6f} EUR total "
        f"({work_run.cost.cost_per_row_eur:.6f} EUR/fila)"
        if work_run.cost.measured and work_run.cost.cost_per_row_eur is not None
        else work_run.cost.note
    )
    st.caption(
        f"**Modelo:** `{work_run.model_id}` | **Tiempo:** {work_run.timings.total_wall_seconds:.2f} s "
        f"({work_run.timings.rows_per_minute or 'N/A'} filas/min) | "
        f"**Tokens:** in={work_run.token_usage.input_tokens:,}, out={work_run.token_usage.output_tokens:,} | "
        f"**Coste estimado:** {cost_txt}"
    )

    if auto_resolved == 0 and len(auto_run.components) > 0:
        st.info(
            "0 aprobaciones automáticas bajo la política provisional activa "
            f"(`{work_run.policy_version}`): recuerda que la política bloquea filas sin material explícito. "
            "Puedes revisar los motivos exactos en la pestaña **Materiales y revisión** o cargar el "
            "dataset sintético para comprobar el camino `RESUELTA`."
        )

    if work_run.row_incidents:
        with st.expander(f"Ver incidencias a nivel de fila ({len(work_run.row_incidents)})", expanded=True):
            inc_df = pd.DataFrame(
                [
                    {
                        "Fila": i.row_number,
                        "ITEM": i.item or "",
                        "Código": i.code.value,
                        "Mensaje": i.message,
                    }
                    for i in work_run.row_incidents
                ]
            )
            st.dataframe(inc_df, use_container_width=True)

    # Exportación XLSX
    st.subheader("Exportación de materiales (.xlsx)")
    if incomplete_sets > 0:
        st.warning(
            f"Hay {incomplete_sets} fila(s)/set(s) incompletos con componentes pendientes de revisión. "
            "La exportación separa estrictamente las hojas `Resueltas`, `Revision_manual`, `Incidencias` y `Traza`."
        )
    st.caption(
        "Aviso: esta exportación prepara materiales normalizados y trazados; NO constituye una RFQ ni ejecuta compras."
    )
    xlsx_bytes = export_run_to_bytes(work_run)
    st.download_button(
        label="Descargar Excel normalizado (.xlsx)",
        data=xlsx_bytes,
        file_name=f"mto_normalizado_{work_run.run_id}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _render_tab_materiales() -> None:
    st.header("2. Materiales y cola de revisión")
    work_run: Optional[RunResult] = st.session_state.working_run_result
    auto_run: Optional[RunResult] = st.session_state.auto_run_result

    if work_run is None or auto_run is None:
        st.info("Ejecuta primero un MTO en la pestaña **Procesamiento**.")
        return

    if not work_run.components:
        st.warning("No se generaron componentes normalizados en esta ejecución (revisa Incidencias).")
        return

    source_by_id = {r.source_id: r for r in work_run.source_rows}
    auto_by_comp_id = {c.component_id: c for c in auto_run.components}

    # Filtros
    f1, f2, f3, f4 = st.columns([1.2, 1.5, 1.2, 1.5])
    with f1:
        status_filter = st.selectbox("Estado", ["Todos", "REVISION_MANUAL", "RESUELTA"])
    with f2:
        all_codes = sorted({r.code.value for c in work_run.components for r in c.review_reasons})
        reason_filter = st.selectbox("Motivo de revisión", ["Todos"] + all_codes)
    with f3:
        all_names = sorted({c.nombre or "(sin nombre)" for c in work_run.components})
        name_filter = st.selectbox("Nombre", ["Todos"] + all_names)
    with f4:
        item_search = st.text_input("Buscar ITEM / texto", value="").strip().lower()

    filtered: list[NormalizedComponent] = []
    for c in work_run.components:
        if status_filter != "Todos" and c.status.value != status_filter:
            continue
        if reason_filter != "Todos" and not any(r.code.value == reason_filter for r in c.review_reasons):
            continue
        if name_filter != "Todos" and (c.nombre or "(sin nombre)") != name_filter:
            continue
        if item_search:
            src_row = source_by_id.get(c.source_id)
            hay = f"{c.item or ''} {c.nombre or ''} {c.norma or ''} {c.calidad or ''} {src_row.descripcion if src_row else ''}".lower()
            if item_search not in hay:
                continue
        filtered.append(c)

    st.caption(f"Mostrando **{len(filtered)}** de **{len(work_run.components)}** componentes.")

    table_df = pd.DataFrame(
        [
            {
                "ID": c.component_id,
                "ITEM": c.item or "",
                "Fila": c.row_number,
                "Nombre": c.nombre or "",
                "Material": c.material or "",
                "Calidad": c.calidad or "",
                "Grupo": c.grupo_calidad or "",
                "Medida": c.medida or "",
                "Longitud": c.longitud or "",
                "Ud_Long": c.unidad_longitud or "",
                "Norma": c.norma or "",
                "Acabado": _format_acabado_display(c.acabado),
                "Cantidad": c.cantidad_final,
                "Ud": c.unidad or "",
                "Estado": c.status.value,
                "Origen": _origin_label(c.resolution_origin),
                "Set_Listo": "SI" if c.set_ready else "NO",
                "Motivos": ", ".join(sorted({r.code.value for r in c.review_reasons})),
            }
            for c in filtered
        ]
    )
    st.dataframe(table_df, use_container_width=True, height=300)

    if not filtered:
        return

    st.divider()
    comp_options = [
        f"{c.component_id} | Fila {c.row_number} (ITEM {c.item or '-'}) | {c.nombre or '?'} | {c.status.value}"
        for c in filtered
    ]
    sel_idx = st.selectbox(
        "Seleccionar componente para inspeccionar evidencia y editar",
        options=list(range(len(filtered))),
        format_func=lambda i: comp_options[i],
    )
    comp = filtered[sel_idx]
    auto_comp = auto_by_comp_id.get(comp.component_id, comp)
    src_row = source_by_id.get(comp.source_id)

    # Panel de detalle (izquierda: evidencia y origen; derecha: edición y revalidación)
    left, right = st.columns([1.25, 1])

    with left:
        st.subheader(f"Evidencia original · {comp.component_id}")
        if src_row is not None:
            st.markdown(
                f"**Hoja:** `{src_row.sheet}` · **Fila Excel:** `{src_row.row_number}` · "
                f"**ITEM:** `{src_row.item or '-'}` · **Cant. origen:** `{src_row.quantity_raw} {src_row.unit_raw or ''}`"
            )
            st.code(
                f"DESCRIPCION: {src_row.descripcion}\n"
                f"MATERIAL   : {src_row.material_col}\n"
                f"MEDIDA     : {src_row.medida_col}",
                language="text",
            )
            with st.expander("Todas las celdas originales de la fila"):
                st.json(src_row.raw_cells)

        # Componentes hermanos del mismo set
        siblings = [c for c in work_run.components if c.source_id == comp.source_id]
        if len(siblings) > 1:
            st.markdown(f"**Componentes hermanos en el mismo set ({len(siblings)}):**")
            sib_df = pd.DataFrame(
                [
                    {
                        "ID": s.component_id,
                        "Rol": s.role,
                        "Nombre": s.nombre or "",
                        "Material": s.material or "",
                        "Calidad": s.calidad or "",
                        "Medida": s.medida or "",
                        "Longitud": f"{s.longitud or ''} {s.unidad_longitud or ''}".strip(),
                        "Norma": s.norma or "",
                        "Acabado": _format_acabado_display(s.acabado),
                        "Cant": s.cantidad_final,
                        "Estado": s.status.value,
                    }
                    for s in siblings
                ]
            )
            st.dataframe(sib_df, use_container_width=True)

        # Motivos de revisión
        st.markdown("**Estado y motivos de revisión:**")
        st.caption(
            f"Snapshot automático: `{auto_comp.status.value}` ({_origin_label(auto_comp.resolution_origin)}) | "
            f"Estado actual: `{comp.status.value}` ({_origin_label(comp.resolution_origin)})"
        )
        if comp.review_reasons:
            for r in comp.review_reasons:
                tag = f"`{r.code.value}`" + (f" · `{r.attribute}`" if r.attribute else "")
                ref = f" *(política `{r.policy_id}`)*" if r.policy_id else (f" *({r.rule_ref})*" if r.rule_ref else "")
                st.warning(f"{tag}: {r.message}{ref}")
        else:
            st.success("Todos los controles aplicables satisfechos (`RESUELTA`).")

        # Traza de normalización
        st.markdown("**Traza por atributo (evidencia → regla/política → valor final):**")
        trace_df = pd.DataFrame(
            [
                {
                    "Atributo": t.attribute,
                    "Literales": ", ".join(t.raw_literals),
                    "Verificado": "" if t.evidence_verified is None else ("SI" if t.evidence_verified else "NO"),
                    "Regla / Política": t.rule_or_policy,
                    "Valor final": "" if t.normalized_value is None else t.normalized_value,
                }
                for t in comp.trace
            ]
        )
        st.dataframe(trace_df, use_container_width=True)

        with st.expander("Evidencias literales detalladas (columna, ámbito, offsets)"):
            ev_rows = []
            for attr in ATTRIBUTE_NAMES:
                for ev in comp.evidences.get(attr, []):
                    ev_rows.append(
                        {
                            "Atributo": attr,
                            "Columna": ev.column,
                            "Literal": ev.literal,
                            "Ámbito": ev.scope.value,
                            "Verificada": ev.verified,
                            "Offsets": (
                                f"{ev.start_offset}:{ev.end_offset}"
                                if ev.start_offset is not None
                                else ""
                            ),
                            "Nota": ev.verification_note or "",
                        }
                    )
            if ev_rows:
                st.dataframe(pd.DataFrame(ev_rows), use_container_width=True)
            else:
                st.caption("Sin evidencias literales registradas.")

    with right:
        st.subheader("Edición humana y revalidación")
        st.caption(
            "Las correcciones pasan por el mismo Policy Gate, quedan auditadas con antes/después "
            "y nunca alteran el snapshot automático usado para evaluación."
        )
        with st.form(key=f"edit_form_{comp.component_id}"):
            nombre_opts = [""] + rules_cfg["nombre"]["canonical_values"]
            curr_nombre = comp.nombre or ""
            if curr_nombre not in nombre_opts:
                nombre_opts.append(curr_nombre)
            new_nombre = st.selectbox("Nombre", nombre_opts, index=nombre_opts.index(curr_nombre))
            new_material = st.text_input("Material (ej. AC, INOX, LATON)", value=comp.material or "")
            new_calidad = st.text_input("Calidad (ej. 8.8, A4-70, 8, B7, 2H)", value=comp.calidad or "")
            new_medida = st.text_input("Medida (ej. M16, 7/8\")", value=comp.medida or "")

            lc1, lc2 = st.columns([2, 1])
            with lc1:
                new_longitud = st.text_input("Longitud (numérica o N/A)", value=comp.longitud or "")
            with lc2:
                lu_opts = ["", "mm", '"']
                curr_lu = comp.unidad_longitud or ""
                if curr_lu not in lu_opts:
                    lu_opts.append(curr_lu)
                new_unidad_long = st.selectbox("Ud. long.", lu_opts, index=lu_opts.index(curr_lu))

            new_norma = st.text_input("Norma (ej. ISO 4017, ASTM A193)", value=comp.norma or "")

            acabado_opts = [""] + rules_cfg["acabado"]["canonical_values"]
            curr_ac = comp.acabado if comp.acabado in acabado_opts else ""
            new_acabado = st.selectbox(
                "Acabado (vacío = sin acabado válido)",
                acabado_opts,
                index=acabado_opts.index(curr_ac),
            )

            new_mult_str = st.text_input(
                "Multiplicador por set",
                value="" if comp.multiplicador is None else f"{comp.multiplicador:g}",
            )

            allow_missing_q = st.checkbox(
                "Autorizar excepción manual de calidad ausente (reglas §5)",
                value=False,
                help="Solo aplicable si el comprador decide crear el material sin calidad tras verificar con ingeniería.",
            )
            author = st.text_input("Autor local", value="comprador_local")
            reason = st.text_area(
                "Motivo de la edición / excepción (obligatorio)",
                placeholder="Ej. Confirmado con ingeniería: acero al carbono y multiplicidad 1 tuerca por set.",
            )

            submitted = st.form_submit_button("Guardar y revalidar (Policy Gate)", type="primary")
            if submitted:
                try:
                    edits: dict[str, Any] = {
                        "nombre": new_nombre,
                        "material": new_material,
                        "calidad": new_calidad,
                        "medida": new_medida,
                        "longitud": new_longitud,
                        "unidad_longitud": new_unidad_long,
                        "norma": new_norma,
                        "acabado": new_acabado,
                        "multiplicador": new_mult_str,
                    }
                    updated = apply_human_edit_and_revalidate(
                        comp,
                        edits,
                        author=author,
                        reason=reason,
                        rules=rules_cfg,
                        policy=policy_cfg,
                        allow_missing_quality_exception=allow_missing_q,
                    )
                    # Actualizar componente en working_run_result (nunca en auto_run_result)
                    for i, existing in enumerate(work_run.components):
                        if existing.component_id == updated.component_id:
                            work_run.components[i] = updated
                            break
                    update_set_readiness(work_run.components, work_run.row_incidents)
                    append_human_edit_audit(
                        work_run.run_id, updated.component_id, updated.human_edits[-1]
                    )
                    st.success(
                        f"Revalidado → `{updated.status.value}` "
                        f"({_origin_label(updated.resolution_origin)})."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"No se pudo guardar la edición: {exc}")

        if comp.human_edits:
            st.markdown(f"**Historial de ediciones humanas ({len(comp.human_edits)}):**")
            for idx_e, ed in enumerate(reversed(comp.human_edits), start=1):
                with st.expander(f"#{idx_e} · {ed.author} · {ed.timestamp_utc[:19]}Z"):
                    st.write(f"**Motivo:** {ed.reason}")
                    st.write(f"**Excepción calidad ausente:** `{ed.allow_missing_quality_exception}`")
                    st.json({"antes": ed.before, "despues": ed.after})


def _render_tab_evaluacion() -> None:
    st.header("3. Evaluación independiente y costes")
    st.caption(
        "Mide el rendimiento SIEMPRE sobre el snapshot automático previo a revisión humana "
        "contra un ground truth manual independiente."
    )

    auto_run: Optional[RunResult] = st.session_state.auto_run_result
    if auto_run is None:
        st.info("Ejecuta primero un archivo MTO en la pestaña **Procesamiento**.")
        return

    col_gt1, col_gt2 = st.columns([2, 1])
    with col_gt1:
        gt_upload = st.file_uploader("Cargar ground truth (.json)", type=["json"], key="gt_uploader")
    with col_gt2:
        gt_options: dict[str, Path] = {}
        priv_gt = PROJECT_ROOT / "data" / "private" / "ground_truth.json"
        synth_gt = PROJECT_ROOT / "data" / "synthetic" / "functional_ground_truth.json"
        if synth_gt.exists():
            gt_options["Dataset sintético funcional (8 filas)"] = synth_gt
        if priv_gt.exists():
            gt_options["Dataset local privado (borrador manual)"] = priv_gt
        selected_gt_label = st.selectbox(
            "O seleccionar ground truth local",
            options=["(ninguno)"] + list(gt_options.keys()),
        )

    gt_dataset = None
    if gt_upload is not None:
        try:
            gt_dataset = load_ground_truth_bytes(gt_upload.getvalue())
        except Exception as exc:
            st.error(f"JSON de ground truth inválido: {exc}")
    elif selected_gt_label in gt_options:
        try:
            gt_dataset = load_ground_truth(gt_options[selected_gt_label])
        except Exception as exc:
            st.error(f"Error cargando ground truth local: {exc}")

    if gt_dataset is not None and st.button("Calcular métricas sobre snapshot automático", type="primary"):
        try:
            st.session_state.last_eval_report = evaluate_run(
                auto_run, gt_dataset, require_automatic_snapshot=True
            )
        except Exception as exc:
            st.error(f"Error al evaluar: {exc}")

    report: Optional[EvaluationReport] = st.session_state.last_eval_report
    if report is None:
        st.info("Selecciona o sube un ground truth y pulsa **Calcular métricas**.")
        return

    st.subheader(f"Resultados medidos · {report.dataset_name}")
    st.caption(
        f"**Estado GT:** `{report.ground_truth_review_status}` | "
        f"**Política run vs GT:** `{report.policy_version_run}` vs `{report.policy_version_gt}` "
        f"({'coincide' if report.policy_version_match else 'NO COINCIDE'}) | "
        f"**Evaluado sobre snapshot automático:** `{'SI' if report.evaluated_on_automatic_snapshot else 'NO'}`"
    )

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("KPI · Automatización correcta filas", report.row_correct_automation.display)
    k2.metric("Precisión aprobación automática", report.approval_precision.display)
    k3.metric("Tasa de error crítico", report.critical_error_rate.display)
    k4.metric("Cobertura automática por comp.", report.component_correct_coverage.display)

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Revisión manual innecesaria", report.unnecessary_manual_review.display)
    s2.metric("Fallos completitud (omisiones)", report.completeness_omission_rate.display)
    s3.metric("Extras / Filas fallidas", f"{report.extra_components} extras / {report.failed_rows} fallos")
    s4.metric("Cantidades correctas", report.quantity_accuracy.display)

    # Desglose por atributo + cobertura de alineación
    st.subheader("Desglose por atributo (pares alineados 1:1)")
    st.caption(
        f"Cobertura de alineación: **{report.alignment_coverage.display}** "
        f"(esperados={report.total_expected_components}, predichos={report.total_predicted_components}, "
        f"omitidos={report.omitted_components}, extras={report.extra_components})."
    )
    attr_df = pd.DataFrame(
        [
            {
                "Atributo": attr,
                "Exactitud": m.display,
                "Aciertos": m.numerator,
                "Evaluables": m.denominator,
                "Excluidos": m.excluded_count,
                "Motivo exclusión": m.excluded_reason or "",
            }
            for attr, m in report.attribute_accuracy.items()
        ]
    )
    st.dataframe(attr_df, use_container_width=True)

    # Coste y latencia vs Objetivos piloto (separados explícitamente)
    col_cost, col_pilot = st.columns(2)
    with col_cost:
        st.subheader("Coste estimado y latencia (datos medidos)")
        if report.cost_per_row_eur is not None:
            st.metric("Coste estimado por fila (EUR)", f"{report.cost_per_row_eur:.6f} €")
            st.write(f"Coste total estimado: **{report.total_cost_eur:.6f} €**")
        else:
            st.metric("Coste estimado por fila", "NO_MEDIDO")
        st.write(
            f"Latencia de reloj: **{report.wall_seconds:.2f} s** "
            f"({report.rows_per_minute or 'N/A'} filas/min)"
        )
        st.caption(report.cost_note)

    with col_pilot:
        st.subheader("Hipótesis de piloto (objetivos, NO compromisos)")
        st.write("- Automatización correcta de filas: **≥ 70,0%**")
        st.write("- Precisión de aprobación automática: **≥ 99,5%** (error crítico ≤ 0,5%)")
        if report.deviations_from_pilot:
            st.markdown("**Desviaciones detectadas:**")
            for dev in report.deviations_from_pilot:
                st.warning(dev)
        else:
            st.success("Sin desviaciones respecto a las hipótesis de piloto en esta muestra.")

    if report.mismatches:
        with st.expander(f"Detalle de discrepancias ({len(report.mismatches)})"):
            mm_df = pd.DataFrame(
                [
                    {
                        "Fila": m.row_number,
                        "ITEM": m.item or "",
                        "Tipo": m.kind,
                        "GT": m.gt_component_id or "",
                        "Pred": m.pred_component_id or "",
                        "Detalle": m.detail,
                    }
                    for m in report.mismatches
                ]
            )
            st.dataframe(mm_df, use_container_width=True)


def load_ground_truth_bytes(raw: bytes):
    from src.evaluation import GroundTruthDataset

    return GroundTruthDataset.model_validate(json.loads(raw.decode("utf-8")))


def main() -> None:
    st.set_page_config(
        page_title="MTO Intelligence · Normalización de Tornillería",
        page_icon="🔩",
        layout="wide",
    )
    _init_session_state()
    model_id, concurrency = _render_sidebar()
    tab1, tab2, tab3 = st.tabs(
        ["1. Procesamiento", "2. Materiales y revisión", "3. Evaluación"]
    )
    with tab1:
        _render_tab_procesamiento(model_id, concurrency)
    with tab2:
        _render_tab_materiales()
    with tab3:
        _render_tab_evaluacion()


if __name__ == "__main__":
    main()
