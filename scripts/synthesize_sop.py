#!/usr/bin/env python3
"""Synthesize a Master US B2B SDR SOP and market stats from scraped LinkedIn JDs."""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

BASE_DIR = Path(__file__).resolve().parent.parent
INPUT_CSV = BASE_DIR / "output" / "us_b2b_sdr_jds_enriched.csv"
OUTPUT_SOP = BASE_DIR / "data" / "master_sdr_sop.md"
OUTPUT_STATS = BASE_DIR / "output" / "linkedin_market_stats.json"


def load_enriched_jds(csv_path: Path) -> list[dict[str, str]]:
    """Load all scraped job descriptions from the enriched CSV."""
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def build_corpus(rows: list[dict[str, str]]) -> str:
    """Format all JDs into a single structured prompt corpus."""
    sections: list[str] = []
    for idx, row in enumerate(rows, start=1):
        sections.append(
            f"--- JOB {idx} ---\n"
            f"job_id: {row.get('job_id', '')}\n"
            f"company_name: {row.get('company_name', '')}\n"
            f"job_title: {row.get('job_title', '')}\n"
            f"location: {row.get('location', '')}\n"
            f"salary_range: {row.get('salary_range', '')}\n"
            f"seniority_level: {row.get('seniority_level', '')}\n"
            f"employment_type: {row.get('employment_type', '')}\n"
            f"industries: {row.get('industries', '')}\n"
            f"posted_time: {row.get('posted_time', '')}\n"
            f"job_url: {row.get('job_url', '')}\n"
            f"full_jd_text:\n{row.get('full_jd_text', '')}\n"
        )
    return "\n".join(sections)


def call_mesh(
    client: OpenAI,
    messages: list[dict[str, str]],
    primary_model: str,
    fallback_model: str | None,
    json_mode: bool = False,
) -> str:
    """Call Mesh API with primary model and automatic fallback on any API error."""
    kwargs: dict[str, Any] = {"messages": messages, "temperature": 0.2}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    try:
        resp = client.chat.completions.create(model=primary_model, **kwargs)
        return (resp.choices[0].message.content or "").strip()
    except Exception as primary_exc:
        if not fallback_model:
            raise
        print(f"Primary model '{primary_model}' failed ({primary_exc}); falling back to '{fallback_model}'...")
        resp = client.chat.completions.create(model=fallback_model, **kwargs)
        return (resp.choices[0].message.content or "").strip()


def parse_strict_json(raw: str) -> dict[str, Any]:
    """Parse JSON response, stripping markdown code fences if present."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def main() -> None:
    load_dotenv(BASE_DIR / ".env")

    base_url = os.getenv("MESH_BASE_URL", "https://api.meshapi.ai/v1")
    api_key = os.getenv("MESH_API_KEY")
    primary_model = os.getenv("MESH_PRIMARY_MODEL", "google/gemini-2.5-flash")
    fallback_model = os.getenv("MESH_FALLBACK_MODEL")

    if not api_key:
        raise RuntimeError("MESH_API_KEY is not set in environment or .env")

    rows = load_enriched_jds(INPUT_CSV)
    if not rows:
        raise RuntimeError(f"No rows found in {INPUT_CSV}")

    corpus = build_corpus(rows)
    client = OpenAI(base_url=base_url, api_key=api_key)

    # Call 1: Master SDR SOP
    sop_prompt = (
        f"You are analyzing {len(rows)} real US B2B SDR/BDR job descriptions scraped from LinkedIn.\n"
        "Synthesize an actionable, well-structured Markdown Standard Operating Procedure (SOP) document "
        "grounded strictly in these job descriptions.\n\n"
        "Include these 5 required sections:\n"
        "1. **Top 7 Daily US B2B SDR Workflows** (ordered by frequency/importance, with concrete daily actions)\n"
        "2. **Most Mentioned Sales Tools & Tech Stack** (CRM, sales engagement, data/prospecting, intelligence)\n"
        "3. **Qualification Frameworks (BANT / MEDDIC / etc.)** (how reps qualify leads and what criteria matter)\n"
        "4. **Salary & Compensation Benchmarks** (base, OTE, ranges, and pay structures observed in the dataset)\n"
        "5. **Outbound Copywriting & Messaging Rules** (personalization, multi-channel cadence, value prop, CTA best practices)\n\n"
        f"Dataset:\n{corpus}"
    )
    sop_md = call_mesh(
        client,
        messages=[
            {"role": "system", "content": "You are a Revenue Operations and B2B Sales Enablement expert."},
            {"role": "user", "content": sop_prompt},
        ],
        primary_model=primary_model,
        fallback_model=fallback_model,
        json_mode=False,
    )
    OUTPUT_SOP.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_SOP.write_text(sop_md + "\n", encoding="utf-8")
    print(f"Saved SOP to {OUTPUT_SOP} ({len(sop_md)} chars)")

    # Call 2: Strict JSON Market Stats
    stats_prompt = (
        f"Analyze all {len(rows)} job descriptions below and return ONLY a valid JSON object "
        "with these exact keys:\n"
        "- `total_jds_analyzed`: integer (must equal "
        f"{len(rows)})\n"
        "- `pct_requiring_outbound_research`: number (0-100, percentage of JDs mentioning account/prospect research, lead sourcing, or list building)\n"
        "- `pct_requiring_multichannel`: number (0-100, percentage of JDs mentioning 2+ channels such as cold calling, email, LinkedIn/social)\n"
        "- `pct_requiring_crm_updates`: number (0-100, percentage of JDs mentioning CRM hygiene, logging, Salesforce/HubSpot updates)\n"
        "- `top_5_tools`: array of 5 strings (the 5 most frequently mentioned sales tools)\n"
        "- `estimated_annual_sdr_cost_usd`: number (estimated annual total cost/OTE in USD for a US B2B SDR based on salaries in the dataset)\n"
        "- `top_10_hiring_companies`: array of 10 objects from the dataset, each with exact keys: "
        "`company_name`, `job_title`, `location`, `salary_range`, `job_url`.\n\n"
        f"Dataset:\n{corpus}"
    )
    raw_stats = call_mesh(
        client,
        messages=[
            {"role": "system", "content": "You are a precise data analyst. Output strictly valid JSON only."},
            {"role": "user", "content": stats_prompt},
        ],
        primary_model=primary_model,
        fallback_model=fallback_model,
        json_mode=True,
    )
    stats_data = parse_strict_json(raw_stats)
    OUTPUT_STATS.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_STATS.write_text(json.dumps(stats_data, indent=2) + "\n", encoding="utf-8")
    print(f"Saved market stats to {OUTPUT_STATS}\n")
    print(OUTPUT_STATS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
