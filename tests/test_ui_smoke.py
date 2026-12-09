"""Test de arranque en frío (smoke test) de la interfaz Streamlit app.py sin red."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"


def test_streamlit_app_boots_cleanly() -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=15)
    at.run()
    assert not at.exception
    # Verifica las 3 pestañas principales de la interfaz
    assert len(at.tabs) == 3
