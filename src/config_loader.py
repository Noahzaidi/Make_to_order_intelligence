"""Carga de configuraciones YAML (rules, policy, pricing) y entorno (.env)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

import yaml
from dotenv import load_dotenv

from src.schemas import CostSummary, TokenUsage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


def load_environment() -> None:
    """Carga variables de entorno desde .env del proyecto y, si existe, del directorio padre.

    No sobrescribe variables ya definidas en el entorno del sistema.
    """
    local_env = PROJECT_ROOT / ".env"
    parent_env = PROJECT_ROOT.parent / ".env"
    if local_env.exists():
        load_dotenv(local_env, override=False)
    if parent_env.exists():
        load_dotenv(parent_env, override=False)


def get_llm_api_key() -> Optional[str]:
    """Obtiene la clave API del entorno sin exponerla en logs."""
    load_environment()
    for var_name in ("MTO_LLM_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_KEY"):
        val = os.getenv(var_name)
        if val and val.strip():
            return val.strip()
    return None


def get_llm_model(default: str = "claude-haiku-5-5") -> str:
    """Devuelve el identificador de modelo configurado por entorno."""
    load_environment()
    return os.getenv("MTO_LLM_MODEL", default).strip() or default


def get_llm_provider(default: str = "anthropic") -> str:
    """Devuelve el proveedor configurado por entorno."""
    load_environment()
    return os.getenv("MTO_LLM_PROVIDER", default).strip().lower() or default


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Archivo YAML inválido (se esperaba un mapa): {path}")
    return data


def load_rules(path: Optional[Path] = None) -> dict[str, Any]:
    return load_yaml(path or (CONFIG_DIR / "rules.yaml"))


def load_policy(path: Optional[Path] = None) -> dict[str, Any]:
    return load_yaml(path or (CONFIG_DIR / "policy.yaml"))


def load_pricing(path: Optional[Path] = None) -> dict[str, Any]:
    return load_yaml(path or (CONFIG_DIR / "pricing.yaml"))


def resolve_model_pricing(
    model_id: str,
    pricing: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Resuelve la tarifa de un modelo en config/pricing.yaml (coincidencia exacta o por prefijo)."""
    pricing_cfg = pricing or load_pricing()
    models = pricing_cfg.get("models", {})
    rate = models.get(model_id)
    if rate is not None:
        return rate
    for key, candidate in models.items():
        if model_id.startswith(key):
            return candidate
    return None


def estimate_cost(
    token_usage: TokenUsage,
    model_id: str,
    rows_attempted: int,
    pricing: Optional[dict[str, Any]] = None,
) -> CostSummary:
    """Calcula el coste estimado de inferencia (USD y EUR) a partir de tokens reales."""
    pricing_cfg = pricing or load_pricing()
    if (
        token_usage.input_tokens == 0
        and token_usage.output_tokens == 0
        and token_usage.cache_creation_input_tokens == 0
        and token_usage.cache_read_input_tokens == 0
    ):
        return CostSummary(
            measured=False,
            note="NO_MEDIDO (sin consumo de tokens registrado)",
        )

    rate = resolve_model_pricing(model_id, pricing_cfg)
    if rate is None:
        return CostSummary(
            measured=False,
            pricing_version=pricing_cfg.get("pricing_version"),
            note=f"NO_MEDIDO (modelo '{model_id}' sin tarifa en config/pricing.yaml)",
        )

    usd = (
        (token_usage.input_tokens / 1_000_000) * float(rate["input_per_mtok_usd"])
        + (token_usage.output_tokens / 1_000_000) * float(rate["output_per_mtok_usd"])
        + (token_usage.cache_creation_input_tokens / 1_000_000)
        * float(rate.get("cache_write_5m_per_mtok_usd", rate["input_per_mtok_usd"]))
        + (token_usage.cache_read_input_tokens / 1_000_000)
        * float(rate.get("cache_read_per_mtok_usd", rate["input_per_mtok_usd"]))
    )
    eur_per_usd = float(pricing_cfg["exchange_rate"]["eur_per_usd"])
    eur = usd * eur_per_usd
    cost_per_row_eur = (eur / rows_attempted) if rows_attempted > 0 else None
    return CostSummary(
        measured=True,
        estimated_cost_usd=round(usd, 6),
        estimated_cost_eur=round(eur, 6),
        cost_per_row_eur=round(cost_per_row_eur, 6) if cost_per_row_eur is not None else None,
        pricing_version=str(pricing_cfg.get("pricing_version", "")),
        exchange_rate_eur_per_usd=eur_per_usd,
        note=(
            "Coste estimado de inferencia calculado con tokens reales y tabla "
            f"pricing.yaml ({pricing_cfg.get('pricing_version')}); no equivale a factura real."
        ),
    )
