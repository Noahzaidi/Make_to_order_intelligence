"""Live Anthropic API integration tests (excluded from offline pytest runs by default).

Run explicitly with valid credentials configured in .env:
    python -m pytest -q -m integration
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.generate_synthetic import generate_functional_fixtures
from src.config_loader import PROJECT_ROOT, get_llm_api_key
from src.evaluation import evaluate_run, load_ground_truth
from src.extraction import AnthropicExtractor
from src.pipeline import run_pipeline_from_excel

pytestmark = pytest.mark.integration


def _require_key() -> None:
    if not get_llm_api_key():
        pytest.skip("No Anthropic API credentials configured for live integration tests.")


def test_integration_synthetic_functional_rows(tmp_path: Path) -> None:
    _require_key()
    xlsx_path, gt_path = generate_functional_fixtures(tmp_path)
    extractor = AnthropicExtractor()
    _, run_res = run_pipeline_from_excel(xlsx_path, extractor=extractor, runs_dir=tmp_path / "runs")
    assert run_res.rows_failed == 0
    report = evaluate_run(run_res, load_ground_truth(gt_path))
    assert report.evaluated_on_automatic_snapshot is True
    assert report.total_auto_approved >= 1
    assert report.critical_error_rate.numerator == 0


def test_integration_optional_local_private_workbook(tmp_path: Path) -> None:
    _require_key()
    local_xlsx = PROJECT_ROOT / "data" / "private" / "MTO_tornilleria.xlsx"
    local_gt = PROJECT_ROOT / "data" / "private" / "ground_truth.json"
    if not local_xlsx.exists() or not local_gt.exists():
        pytest.skip("Optional local private workbook not present in data/private/.")

    extractor = AnthropicExtractor()
    _, run_res = run_pipeline_from_excel(local_xlsx, extractor=extractor, runs_dir=tmp_path / "runs")
    assert run_res.rows_failed == 0
    report = evaluate_run(run_res, load_ground_truth(local_gt))
    assert report.evaluated_on_automatic_snapshot is True
    assert report.critical_error_rate.numerator == 0
