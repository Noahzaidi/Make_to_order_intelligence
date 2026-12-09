"""Test de arranque en frío (smoke test) de la interfaz Streamlit app.py sin red."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"


def test_streamlit_app_boots_cleanly() -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=90)
    at.run()
    assert not at.exception
    # Verifica las 3 pestañas principales de la interfaz
    assert len(at.tabs) == 3


def test_upload_fingerprint_detects_same_filename_content_changes() -> None:
    from app import compute_upload_fingerprint

    fp_v1 = compute_upload_fingerprint("MTO_proyecto.xlsx", b"workbook-bytes-v1")
    fp_v2 = compute_upload_fingerprint("MTO_proyecto.xlsx", b"workbook-bytes-v2")
    fp_other_name = compute_upload_fingerprint("MTO_otro.xlsx", b"workbook-bytes-v1")
    assert fp_v1 != fp_v2
    assert fp_v1 != fp_other_name
    assert fp_v1 == compute_upload_fingerprint("MTO_proyecto.xlsx", b"workbook-bytes-v1")


def test_sync_uploaded_workbook_resets_state_on_same_name_revision_and_failure() -> None:
    import io

    import openpyxl

    from app import sync_uploaded_workbook

    def _xlsx(desc: str) -> bytes:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "MTO"
        ws.append(["ITEM", "DESCRIPCION", "CANT.", "UD"])
        ws.append(["1", desc, 10, "uds"])
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return buf.getvalue()

    def _invalid_xlsx() -> bytes:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["FOO", "BAR"])
        ws.append(["1", "2"])
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return buf.getvalue()

    state: dict[str, object] = {}
    v1_bytes = _xlsx("Tornillo M10x40")

    # 1. Initial upload
    err1 = sync_uploaded_workbook(state, "MTO.xlsx", v1_bytes)
    assert err1 is None
    assert state["ingestion_result"] is not None
    assert state["ingestion_result"].rows[0].descripcion == "Tornillo M10x40"
    # Simulate derived run/eval state produced from v1
    state["auto_run_result"] = "run_v1"
    state["working_run_result"] = "work_v1"
    state["last_eval_report"] = "eval_v1"

    # 2. Same filename + same bytes -> no reload, derived state kept
    err_same = sync_uploaded_workbook(state, "MTO.xlsx", v1_bytes)
    assert err_same is None
    assert state["auto_run_result"] == "run_v1"

    # 3. Same filename + revised bytes -> MUST reload and wipe stale derived state
    err2 = sync_uploaded_workbook(state, "MTO.xlsx", _xlsx("Tornillo M16x80"))
    assert err2 is None
    assert state["ingestion_result"].rows[0].descripcion == "Tornillo M16x80"
    assert state["auto_run_result"] is None
    assert state["working_run_result"] is None
    assert state["last_eval_report"] is None

    # Populate derived state again from v2
    state["auto_run_result"] = "run_v2"
    state["working_run_result"] = "work_v2"
    state["last_eval_report"] = "eval_v2"

    # 4. Same filename + invalid workbook -> MUST clear ingestion_result and derived state on error
    err3 = sync_uploaded_workbook(state, "MTO.xlsx", _invalid_xlsx())
    assert err3 is not None
    assert state["ingestion_result"] is None
    assert state["auto_run_result"] is None
    assert state["working_run_result"] is None
    assert state["last_eval_report"] is None
