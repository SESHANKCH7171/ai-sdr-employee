"""Central configuration and tiered Mesh model settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

DAILY_QUOTA_CAPS: dict[str, int] = {
    "tavily": 30,
    "serper": 75,
    "serpapi": 3,
    "apollo_match": 10,
    "getprospect": 10,
}

# Approximate per-1M token USD pricing for mission circuit-breaker accounting
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "google/gemini-2.5-flash": (0.15, 0.60),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "anthropic/claude-3.5-sonnet": (3.00, 15.00),
    "anthropic/claude-3.7-sonnet": (3.00, 15.00),
    "anthropic/claude-opus-4": (15.00, 75.00),
}


@dataclass(frozen=True)
class Settings:
    mesh_api_key: str
    mesh_base_url: str
    mesh_triage_model: str
    mesh_writer_model: str
    mesh_fallback_model: str
    enable_jev_stage1a: bool
    jev_model_id: str
    max_mission_cost_usd: float
    tavily_api_key: str
    serper_api_key: str
    serpapi_api_key: str
    apollo_api_key: str
    getprospect_api_key: str
    booking_link: str


def get_settings() -> Settings:
    """Read current environment settings safely without failing on optional keys."""
    load_dotenv(ENV_PATH, override=False)
    return Settings(
        mesh_api_key=(os.getenv("MESH_API_KEY") or "").strip(),
        mesh_base_url=(os.getenv("MESH_BASE_URL") or "https://api.meshapi.ai/v1").strip(),
        mesh_triage_model=(
            os.getenv("MESH_TRIAGE_MODEL")
            or os.getenv("MESH_PRIMARY_MODEL")
            or "google/gemini-2.5-flash"
        ).strip(),
        mesh_writer_model=(
            os.getenv("MESH_WRITER_MODEL")
            or os.getenv("MESH_PRIMARY_MODEL")
            or "google/gemini-2.5-flash"
        ).strip(),
        mesh_fallback_model=(os.getenv("MESH_FALLBACK_MODEL") or "openai/gpt-4o-mini").strip(),
        enable_jev_stage1a=(os.getenv("ENABLE_JEV_STAGE1A") or "false").strip().lower() in ("1", "true", "yes"),
        jev_model_id=(os.getenv("JEV_MODEL_ID") or "typesafe/jev-1.13").strip(),
        max_mission_cost_usd=float(os.getenv("MAX_MISSION_COST_USD") or "0.50"),
        tavily_api_key=(os.getenv("TAVILY_API_KEY") or "").strip(),
        serper_api_key=(os.getenv("SERPER_API_KEY") or "").strip(),
        serpapi_api_key=(os.getenv("SERPAPI_KEY") or "").strip(),
        apollo_api_key=(os.getenv("APOLLO_API_KEY") or "").strip(),
        getprospect_api_key=(os.getenv("GETPROSPECT_API_KEY") or "").strip(),
        booking_link="https://cal.com/seshank-ai-labs/15min",
    )
