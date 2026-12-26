"""AI SDR Employee v2 — Non-Linear LangGraph Multi-Agent Backend (FastAPI + Mesh API).

Mountable into backend/main.py via `v2_router` and runnable standalone via:
  uvicorn backend.langgraph_v2:app --port 8000 --reload

Architecture:
  Node 0: client_brain_node         -> Persistent ICP + Hard-Disqualification Spec (v2_missions)
  Node 1: supervisor_node           -> Pops CSV batch OR runs autonomous zero-CSV discovery
  Node 2: parallel_workers_node     -> Concurrent scouts (<30d Tavily/Serper/Perplexity + Buyer/SMTP verify)
  Node 3: adversarial_verifier_node -> Independent critic (ICP fit, <30d verbatim quote + URL, verified email, <65w copy)
  Loop  : route_after_verification  -> Replaces rejected leads until target_count or max_iterations is reached
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import smtplib
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncGenerator, Literal, Optional, TypedDict
from urllib.parse import urlparse

import dns.resolver
import httpx
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field, field_validator

from .agents import _strip_json_fences, normalize_target_domain, scrape_url_text_async
from .config import get_settings
from .database import DB_WRITE_LOCK, _connect
from .guardrails import (
    BANNED_BUZZWORDS,
    PLACEHOLDER_REGEX,
    UNTRUSTED_DATA_SYSTEM_RULE,
    _normalize_for_verbatim,
    is_client_claim_misattribution,
    is_client_proof_url,
    validate_grounded_url,
    wrap_untrusted,
)
from .quota import _is_blocked_domain, getprospect_find_email, verify_email_mx

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Model Routing & Pricing (aligned with live Mesh API catalog)
# ---------------------------------------------------------------------------

MODEL_ROUTES = {
    "orchestrator": os.getenv("MODEL_ORCHESTRATOR", "anthropic/claude-sonnet-5.5"),
    "worker": os.getenv("MODEL_WORKER", "google/gemini-2.5-flash"),
    "worker_fallback": os.getenv("MODEL_WORKER_FALLBACK", "openai/gpt-4o-mini"),
    "verifier": os.getenv("MODEL_VERIFIER", "anthropic/claude-sonnet-5.5"),
    "search_llm": os.getenv("MODEL_SEARCH_LLM", "perplexity/sonar-pro-search"),
}

MODEL_COSTS_PER_1M: dict[str, tuple[float, float]] = {
    "anthropic/claude-sonnet-5.5": (2.00, 10.00),
    "google/gemini-3.1-pro": (2.00, 12.00),
    "google/gemini-2.5-flash": (0.30, 2.50),
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "perplexity/sonar-pro-search": (3.00, 15.00),
}

EXCLUDED_DISCOVERY_DOMAINS = {
    "linkedin.com",
    "ycombinator.com",
    "crunchbase.com",
    "g2.com",
    "capterra.com",
    "wikipedia.org",
    "medium.com",
    "substack.com",
    "github.com",
    "reddit.com",
    "glassdoor.com",
    "indeed.com",
    "greenhouse.io",
    "ashbyhq.com",
    "lever.co",
}

FIRST_PERSON_PLURAL_REGEX = re.compile(r"\b(?:we|we're|we've|we'll|our|ours|us)\b", re.IGNORECASE)
LINK_OR_PRICING_REGEX = re.compile(
    r"(?:https?://|www\.|\$\s*\d|\b(?:pricing|price|retainer|usd)\b)",
    re.IGNORECASE,
)


class MissionBudgetExceeded(RuntimeError):
    """Raised when a v2 LangGraph mission hits its USD spend cap."""


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------

class ClientBrainSpec(BaseModel):
    company_name: str
    domain: str
    product_summary: str
    required_tech_or_connectors: list[str] = Field(default_factory=list)
    target_icp: str
    hard_disqualifiers: list[str] = Field(default_factory=list)
    buyer_titles: list[str] = Field(default_factory=list)
    discovery_queries: list[str] = Field(default_factory=list)


class BuyingSignal(BaseModel):
    signal_type: str
    summary: str
    evidence_quote: str = ""
    source_url: str
    published_date: str = ""
    days_old: int = 0

    @field_validator("signal_type", "summary", "evidence_quote", "source_url", "published_date", mode="before")
    @classmethod
    def _coerce_str(cls, v: Any) -> str:
        return "" if v is None else str(v)

    @field_validator("days_old", mode="before")
    @classmethod
    def _coerce_days_old(cls, v: Any) -> int:
        if v is None or v == "":
            return 0
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0


class CandidateLead(BaseModel):
    company_name: str
    domain: str
    website_summary: str = ""
    signals: list[BuyingSignal] = Field(default_factory=list)
    decision_maker_name: str = ""
    decision_maker_title: str = ""
    decision_maker_linkedin: str = ""
    decision_maker_email: str = ""
    email_verified: bool = False
    email_verification_status: str = ""


class VerifiedLead(CandidateLead):
    priority_tier: Literal["P1", "P2"]
    why_picked: str
    email_1_subject: str
    email_1_body: str
    linkedin_note: str


class RejectedLead(BaseModel):
    company_name: str
    domain: str
    failed_gate: Literal[
        "ICP_MISMATCH",
        "STALE_OR_MISSING_SIGNAL",
        "UNVERIFIED_BUYER",
        "COPY_NONCOMPLIANT",
    ]
    reason: str


class MissionRequest(BaseModel):
    client_url: str = Field(min_length=3)
    client_icp_prompt: str = Field(min_length=3)
    mode: Literal["demo_3", "pilot_30"] = "demo_3"
    uploaded_domains: list[str] = Field(default_factory=list)
    max_iterations: int = Field(default=4, ge=1, le=12)
    max_cost_usd: float | None = Field(default=None, gt=0.0, le=20.0)


# ---------------------------------------------------------------------------
# LangGraph State Schema
# ---------------------------------------------------------------------------

class SDRGraphState(TypedDict):
    mission_id: str
    client_url: str
    client_icp_prompt: str
    mode: Literal["demo_3", "pilot_30"]
    target_count: int
    max_cost_usd: float
    total_cost_usd: float
    budget_exhausted: bool
    uploaded_domains: list[str]
    seen_domains: list[str]
    client_brain: Optional[dict[str, Any]]
    current_batch: list[str]
    scouted_candidates: list[dict[str, Any]]
    verified_leads: list[dict[str, Any]]
    rejected_leads: list[dict[str, Any]]
    iteration: int
    max_iterations: int
    status_events: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# Isolated v2 SQLite Persistence (v2_* tables inside sdr.db)
# ---------------------------------------------------------------------------

def init_v2_db() -> None:
    """Create isolated v2 LangGraph tables in sdr.db without altering v1 schemas."""
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS v2_missions (
                    id TEXT PRIMARY KEY,
                    client_url TEXT NOT NULL,
                    icp_prompt TEXT NOT NULL,
                    client_brain_json TEXT,
                    mode TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS v2_prospects (
                    id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    company_name TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    priority_tier TEXT NOT NULL,
                    why_picked TEXT NOT NULL,
                    signals_json TEXT NOT NULL,
                    decision_maker_name TEXT,
                    decision_maker_title TEXT,
                    decision_maker_email TEXT,
                    decision_maker_linkedin TEXT,
                    email_verification_status TEXT NOT NULL DEFAULT '',
                    email_1_subject TEXT,
                    email_1_body TEXT,
                    linkedin_note TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (mission_id) REFERENCES v2_missions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS v2_api_usage_logs (
                    id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    model TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    completion_tokens INTEGER NOT NULL,
                    estimated_usd REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.commit()


def _get_mission_cost(mission_id: str) -> float:
    with _connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(estimated_usd), 0.0) AS total FROM v2_api_usage_logs WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()
    return float(row["total"] if row else 0.0)


def log_v2_api_usage(
    mission_id: str,
    role: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    in_rate, out_rate = MODEL_COSTS_PER_1M.get(model, (1.0, 5.0))
    est_usd = (prompt_tokens / 1_000_000) * in_rate + (completion_tokens / 1_000_000) * out_rate
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO v2_api_usage_logs
                (id, mission_id, role, model, prompt_tokens, completion_tokens, estimated_usd, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    mission_id,
                    role,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    round(est_usd, 6),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
    return est_usd


def save_v2_mission(
    mission_id: str,
    client_url: str,
    icp_prompt: str,
    brain_json: str,
    mode: str,
) -> None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO v2_missions
                (id, client_url, icp_prompt, client_brain_json, mode, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    mission_id,
                    client_url,
                    icp_prompt,
                    brain_json,
                    mode,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()


def save_verified_prospect(mission_id: str, lead: VerifiedLead) -> None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO v2_prospects (
                    id, mission_id, company_name, domain, priority_tier, why_picked,
                    signals_json, decision_maker_name, decision_maker_title,
                    decision_maker_email, decision_maker_linkedin,
                    email_verification_status, email_1_subject, email_1_body,
                    linkedin_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    mission_id,
                    lead.company_name,
                    lead.domain,
                    lead.priority_tier,
                    lead.why_picked,
                    json.dumps([s.model_dump() for s in lead.signals]),
                    lead.decision_maker_name,
                    lead.decision_maker_title,
                    lead.decision_maker_email,
                    lead.decision_maker_linkedin,
                    lead.email_verification_status,
                    lead.email_1_subject,
                    lead.email_1_body,
                    lead.linkedin_note,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()


def get_v2_mission_detail(mission_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        m = conn.execute("SELECT * FROM v2_missions WHERE id = ?", (mission_id,)).fetchone()
        if not m:
            return None
        prospects = conn.execute(
            "SELECT * FROM v2_prospects WHERE mission_id = ? ORDER BY created_at ASC",
            (mission_id,),
        ).fetchall()
        logs = conn.execute(
            "SELECT role, model, prompt_tokens, completion_tokens, estimated_usd, created_at "
            "FROM v2_api_usage_logs WHERE mission_id = ? ORDER BY created_at ASC",
            (mission_id,),
        ).fetchall()

    result = dict(m)
    if result.get("client_brain_json"):
        result["client_brain"] = json.loads(result["client_brain_json"])
    result["prospects"] = [
        {**dict(p), "signals": json.loads(p["signals_json"])} for p in prospects
    ]
    result["usage_logs"] = [dict(row) for row in logs]
    result["total_cost_usd"] = round(sum(float(r["estimated_usd"]) for r in logs), 6)
    return result


# ---------------------------------------------------------------------------
# Deterministic Verification & Guardrail Helpers
# ---------------------------------------------------------------------------

def _is_valid_company_domain(domain: str, client_domain: str = "") -> bool:
    host, _ = normalize_target_domain(domain)
    if not host or "." not in host:
        return False
    if client_domain and host == client_domain:
        return False
    if _is_blocked_domain(f"https://{host}") or is_client_proof_url(f"https://{host}"):
        return False
    return not any(host == d or host.endswith(f".{d}") for d in EXCLUDED_DISCOVERY_DOMAINS)


ATS_HOST_SUFFIXES = (
    "greenhouse.io",
    "ashbyhq.com",
    "lever.co",
    "workable.com",
    "rippling.com",
    "bamboohr.com",
    "smartrecruiters.com",
)

RELATIVE_AGE_REGEX = re.compile(
    r"\b(\d+)\s+(hour|hours|hr|hrs|day|days|week|weeks|month|months)\s+ago\b",
    re.IGNORECASE,
)

STALE_YEAR_IN_URL_REGEX = re.compile(r"/(?:201\d|202[0-5])(?:[-/]|$)")


def _is_active_ats_or_careers_url(url: str) -> bool:
    try:
        parsed = urlparse(url if url.startswith(("http://", "https://")) else f"https://{url}")
        host = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path.lower()
        return any(host == s or host.endswith(f".{s}") for s in ATS_HOST_SUFFIXES) or "/careers" in path or "/jobs" in path
    except Exception:
        return False


def _parse_signal_age_days(raw_date: str, source_url: str, today: date) -> tuple[str, int] | None:
    """Parse ISO, month-name, or relative age dates; allow active live ATS URLs without stale years."""
    cleaned = (raw_date or "").strip()
    if STALE_YEAR_IN_URL_REGEX.search(source_url or ""):
        return None

    if cleaned:
        m = RELATIVE_AGE_REGEX.search(cleaned)
        if m:
            qty = int(m.group(1))
            unit = m.group(2).lower()
            if unit.startswith(("hour", "hr")):
                days = 0
            elif unit.startswith("day"):
                days = qty
            elif unit.startswith("week"):
                days = qty * 7
            elif unit.startswith("month"):
                days = qty * 30
            else:
                days = 999
            if 0 <= days <= 30:
                return (today - timedelta(days=days)).isoformat(), days
            return None

        for fmt in ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%Y/%m/%d"):
            try:
                sample = cleaned[:10] if fmt in ("%Y-%m-%d", "%Y/%m/%d") else cleaned
                pub = datetime.strptime(sample, fmt).date()
                actual_days = (today - pub).days
                if -1 <= actual_days <= 30:
                    return pub.isoformat(), max(0, actual_days)
                return None
            except ValueError:
                continue

    if _is_active_ats_or_careers_url(source_url):
        return today.isoformat(), 0
    return None


def verify_signals_deterministically(
    signals: list[BuyingSignal],
    allowed_urls: list[str],
    source_texts: list[str],
    today_utc: date | None = None,
) -> list[BuyingSignal]:
    """Keep only signals with grounded <30d URLs, real/ATS dates, and verbatim snippet support."""
    today = today_utc or datetime.now(timezone.utc).date()
    norm_corpus = _normalize_for_verbatim(" ".join(t for t in source_texts if t))
    verified: list[BuyingSignal] = []

    for sig in signals:
        if is_client_proof_url(sig.source_url) or is_client_claim_misattribution(
            f"{sig.summary} {sig.evidence_quote}", sig.source_url
        ):
            continue

        grounded_url, unverified_url = validate_grounded_url(sig.source_url, allowed_urls)
        if unverified_url or not grounded_url:
            continue

        parsed_age = _parse_signal_age_days(sig.published_date, grounded_url, today)
        if parsed_age is None:
            continue
        norm_pub_date, actual_days = parsed_age

        norm_quote = _normalize_for_verbatim(sig.evidence_quote)
        if len(norm_quote) < 16 or len(norm_quote.split()) < 4:
            continue
        if norm_corpus and norm_quote not in norm_corpus:
            continue

        verified.append(
            BuyingSignal(
                signal_type=sig.signal_type,
                summary=sig.summary,
                evidence_quote=sig.evidence_quote.strip(),
                source_url=grounded_url,
                published_date=norm_pub_date,
                days_old=actual_days,
            )
        )

    return verified


def validate_v2_outbound_copy(
    email_subject: str,
    email_body: str,
    linkedin_note: str,
) -> tuple[bool, list[str]]:
    """Enforce solo-founder voice, zero em dashes/links/placeholders, and <=65w email limit."""
    violations: list[str] = []
    fields = {
        "email_1_subject": email_subject or "",
        "email_1_body": email_body or "",
        "linkedin_note": linkedin_note or "",
    }

    for name, val in fields.items():
        if PLACEHOLDER_REGEX.search(val):
            violations.append(f"{name}: contains bracketed placeholder")
        if "\u2014" in val or "\u2013" in val or "--" in val:
            violations.append(f"{name}: contains em/en dash or double hyphen")
        if "!" in val:
            violations.append(f"{name}: contains exclamation mark")
        for pat in BANNED_BUZZWORDS:
            if re.search(pat, val, re.IGNORECASE):
                violations.append(f"{name}: contains banned buzzword")

    if FIRST_PERSON_PLURAL_REGEX.search(email_body or "") or FIRST_PERSON_PLURAL_REGEX.search(linkedin_note or ""):
        violations.append("copy uses plural pronouns ('we'/'our'/'us') instead of solo 'I'")

    if LINK_OR_PRICING_REGEX.search(email_body or ""):
        violations.append("email_1_body: contains link or pricing terms")

    word_count = len((email_body or "").split())
    if word_count == 0 or word_count > 65:
        violations.append(f"email_1_body: {word_count} words (must be 1..65)")

    if len((linkedin_note or "").strip()) == 0 or len((linkedin_note or "").strip()) > 295:
        violations.append(f"linkedin_note: {len((linkedin_note or '').strip())} chars (must be 1..295)")

    return len(violations) == 0, violations


async def verify_email_smtp_deliverability(email: str, *, allow_catch_all: bool) -> tuple[bool, str]:
    """Verify MX plus live SMTP RCPT probe with catch-all detection so hard bounces never pass."""
    cleaned = (email or "").strip().lower()
    if not cleaned or "@" not in cleaned:
        return False, "invalid_syntax"

    mx_status = await verify_email_mx(cleaned)
    if mx_status == "undeliverable":
        return False, "no_mx_record"

    domain = cleaned.split("@", 1)[1]

    def _smtp_probe() -> str:
        try:
            records = sorted(
                (r.preference, str(r.exchange).rstrip("."))
                for r in dns.resolver.resolve(domain, "MX", lifetime=5.0)
            )
            if not records:
                return "no_mx_record"
            mx_host = records[0][1]

            with smtplib.SMTP(mx_host, 25, timeout=6.0) as server:
                server.helo("seshankailabs.com")
                server.mail("verify@seshankailabs.com")

                probe_addr = f"z9x8check{uuid.uuid4().hex[:8]}@{domain}"
                probe_code, _ = server.rcpt(probe_addr)
                is_catch_all = probe_code == 250

                code, _ = server.rcpt(cleaned)
                if code >= 500:
                    return "smtp_rejected"
                if code == 250:
                    return "catch_all" if is_catch_all else "smtp_verified"
                return f"smtp_temp_{code}"
        except Exception:
            return "mx_only_smtp_unreachable"

    probe_result = await asyncio.to_thread(_smtp_probe)
    if probe_result == "smtp_rejected":
        return False, "smtp_rejected"
    if probe_result == "smtp_verified":
        return True, "smtp_verified"
    if probe_result == "catch_all":
        return (allow_catch_all, "catch_all_api_verified" if allow_catch_all else "catch_all_untrusted")
    return (allow_catch_all, probe_result)


# ---------------------------------------------------------------------------
# External Clients (Mesh API, Live Signal Search Waterfall, Buyer Discovery)
# ---------------------------------------------------------------------------

class MeshLLMClient:
    """Async Mesh API router using backend/config.py settings and USD budget tracking."""

    async def complete_json(
        self,
        mission_id: str,
        role: Literal["orchestrator", "worker", "verifier", "search_llm"],
        system_prompt: str,
        user_prompt: str,
        *,
        max_cost_usd: float = 2.0,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        settings = get_settings()
        if not settings.mesh_api_key:
            raise RuntimeError("MESH_API_KEY is not configured in .env")
        if _get_mission_cost(mission_id) >= max_cost_usd:
            raise MissionBudgetExceeded(f"Mission {mission_id} reached ${max_cost_usd:.2f} spend cap")

        mesh_base = settings.mesh_base_url.rstrip("/")
        model = MODEL_ROUTES[role]
        headers = {
            "Authorization": f"Bearer {settings.mesh_api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if role != "search_llm":
            payload["response_format"] = {"type": "json_object"}

        async with httpx.AsyncClient(timeout=45.0) as client:
            try:
                resp = await client.post(f"{mesh_base}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
            except httpx.HTTPError:
                if role == "worker":
                    model = MODEL_ROUTES["worker_fallback"]
                    payload["model"] = model
                    resp = await client.post(f"{mesh_base}/chat/completions", headers=headers, json=payload)
                    resp.raise_for_status()
                else:
                    raise

            data = resp.json()
            usage = data.get("usage", {})
            log_v2_api_usage(
                mission_id=mission_id,
                role=role,
                model=model,
                prompt_tokens=int(usage.get("prompt_tokens", 0)),
                completion_tokens=int(usage.get("completion_tokens", 0)),
            )
            content = data["choices"][0]["message"]["content"] or "{}"
            return json.loads(_strip_json_fences(content))


class LiveSignalSearchClient:
    """<30-day web search: Perplexity Search -> Tavily (30d) + Serper (qdr:m) -> Mesh Sonar."""

    async def search_recent(
        self,
        query: str,
        *,
        mission_id: str = "",
        max_results: int = 5,
        recency_days: int = 30,
    ) -> list[dict[str, Any]]:
        settings = get_settings()
        perplexity_key = (os.getenv("PERPLEXITY_API_KEY") or "").strip()
        collected: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        def _append_result(title: str, url: str, content: str, published: str = "") -> None:
            clean_url = (url or "").strip()
            if not clean_url or clean_url in seen_urls:
                return
            if _is_blocked_domain(clean_url) or is_client_proof_url(clean_url):
                return
            seen_urls.add(clean_url)
            collected.append(
                {
                    "title": (title or "").strip(),
                    "url": clean_url,
                    "content": (content or "").strip()[:1200],
                    "published_date": (published or "").strip(),
                }
            )

        async with httpx.AsyncClient(timeout=20.0) as client:
            if perplexity_key:
                try:
                    resp = await client.post(
                        "https://api.perplexity.ai/search",
                        headers={"Authorization": f"Bearer {perplexity_key}"},
                        json={
                            "query": query,
                            "max_results": max_results,
                            "search_recency_filter": "month",
                        },
                    )
                    if resp.status_code == 200:
                        for r in resp.json().get("results", []):
                            _append_result(
                                r.get("title", ""),
                                r.get("url", ""),
                                r.get("snippet") or r.get("content", ""),
                                r.get("date", ""),
                            )
                        if collected:
                            return collected[:max_results]
                except Exception:
                    pass

            if settings.tavily_api_key:
                try:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        json={
                            "api_key": settings.tavily_api_key,
                            "query": query,
                            "search_depth": "advanced",
                            "max_results": max_results,
                            "days": recency_days,
                        },
                    )
                    if resp.status_code == 200:
                        for r in resp.json().get("results", []):
                            _append_result(
                                r.get("title", ""),
                                r.get("url", ""),
                                r.get("content", ""),
                                r.get("published_date", ""),
                            )
                except Exception:
                    pass

            if settings.serper_api_key and len(collected) < max_results:
                try:
                    body: dict[str, Any] = {"q": query, "num": max_results}
                    if recency_days <= 31:
                        body["tbs"] = "qdr:m"
                    resp = await client.post(
                        "https://google.serper.dev/search",
                        headers={
                            "X-API-KEY": settings.serper_api_key,
                            "Content-Type": "application/json",
                        },
                        json=body,
                    )
                    if resp.status_code == 200:
                        for r in resp.json().get("organic", []):
                            _append_result(
                                r.get("title", ""),
                                r.get("link", ""),
                                r.get("snippet", ""),
                                r.get("date", ""),
                            )
                except Exception:
                    pass

        if not collected and settings.mesh_api_key and mission_id:
            try:
                sys_p = (
                    "Return JSON {\"results\": [{\"title\": \"...\", \"url\": \"...\", "
                    "\"content\": \"verbatim excerpt\", \"published_date\": \"YYYY-MM-DD\"}]}. "
                    "Only include live results from the last 30 days."
                )
                raw = await mesh_llm.complete_json(mission_id, "search_llm", sys_p, query)
                for r in raw.get("results", []):
                    _append_result(
                        r.get("title", ""),
                        r.get("url", ""),
                        r.get("content", ""),
                        r.get("published_date", ""),
                    )
            except Exception:
                pass

        return collected[:max_results]


class BuyerVerificationClient:
    """Finds operational buyers via Apollo -> Serper LinkedIn + GetProspect, then verifies SMTP."""

    def __init__(self) -> None:
        self._apollo_disabled = False

    async def find_and_verify_buyer(
        self,
        *,
        mission_id: str,
        domain: str,
        company_name: str,
        titles: list[str],
        team_context: str,
    ) -> dict[str, Any]:
        settings = get_settings()
        target_titles = titles or ["Founder", "CEO", "Co-Founder", "VP Sales", "Head of Growth"]
        candidate: dict[str, Any] = {
            "decision_maker_name": "",
            "decision_maker_title": "",
            "decision_maker_linkedin": "",
            "decision_maker_email": "",
            "email_verified": False,
            "email_verification_status": "unverified",
        }
        api_verified_email = False

        # 1. Apollo search (auto-disables cleanly for session if 401/403 key error)
        if settings.apollo_api_key and not self._apollo_disabled:
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        "https://api.apollo.io/api/v1/mixed_people/search",
                        headers={
                            "X-Api-Key": settings.apollo_api_key,
                            "Content-Type": "application/json",
                        },
                        json={
                            "q_organization_domains": domain,
                            "person_titles": target_titles,
                            "per_page": 5,
                        },
                    )
                    if resp.status_code in (401, 403):
                        self._apollo_disabled = True
                    elif resp.status_code == 200:
                        for person in resp.json().get("people", []):
                            first = (person.get("first_name") or "").strip()
                            last = (person.get("last_name") or "").strip()
                            name = (person.get("name") or f"{first} {last}").strip()
                            if not name or "*" in name:
                                continue
                            candidate["decision_maker_name"] = name
                            candidate["decision_maker_title"] = (person.get("title") or "").strip()
                            candidate["decision_maker_linkedin"] = (person.get("linkedin_url") or "").strip()
                            email = (person.get("email") or "").strip().lower()
                            if email and (person.get("email_status") or "").lower() == "verified":
                                candidate["decision_maker_email"] = email
                                api_verified_email = True
                            break
            except Exception:
                pass

        # 2. Serper LinkedIn + site context fallback if no buyer name found yet
        if not candidate["decision_maker_name"]:
            li_hits: list[dict[str, Any]] = []
            if settings.serper_api_key:
                merged_titles = list(dict.fromkeys([*target_titles[:3], "Founder", "Co-Founder", "CEO"]))
                queries = [
                    f'site:linkedin.com/in ("{company_name}" OR "{domain}") (' + " OR ".join(f'"{t}"' for t in target_titles[:4]) + ")",
                    f'site:linkedin.com/in ("{company_name}" OR "{domain}") ("Founder" OR "Co-Founder" OR "CEO")',
                ]
                try:
                    async with httpx.AsyncClient(timeout=15.0) as client:
                        for q in queries:
                            resp = await client.post(
                                "https://google.serper.dev/search",
                                headers={
                                    "X-API-KEY": settings.serper_api_key,
                                    "Content-Type": "application/json",
                                },
                                json={"q": q, "num": 5},
                            )
                            if resp.status_code == 200:
                                hits = resp.json().get("organic", [])
                                if hits:
                                    li_hits.extend(hits)
                                    break
                except Exception:
                    pass
                target_titles = merged_titles

            if li_hits or team_context:
                allowed_li = [
                    str(h.get("link") or "").strip()
                    for h in li_hits
                    if "linkedin.com/in/" in str(h.get("link") or "").lower()
                ]
                sys_p = (
                    f"{UNTRUSTED_DATA_SYSTEM_RULE}\n"
                    "Identify ONE current operational buyer (never a board member or advisor). "
                    "Only use a real linkedin.com/in/ URL from LinkedIn hits (never a Google redirect). "
                    "Return JSON: {\"name\": \"\", \"title\": \"\", \"linkedin_url\": \"\"}."
                )
                usr_p = (
                    f"Company: {company_name} ({domain})\n"
                    f"Target titles: {target_titles}\n"
                    f"LinkedIn hits: {wrap_untrusted(json.dumps(li_hits), 2500)}\n"
                    f"Website context: {wrap_untrusted(team_context, 2500)}"
                )
                try:
                    parsed = await mesh_llm.complete_json(mission_id, "worker", sys_p, usr_p)
                    name = (parsed.get("name") or "").strip()
                    if name and len(name.split()) >= 2:
                        candidate["decision_maker_name"] = name
                        candidate["decision_maker_title"] = (parsed.get("title") or "").strip()
                        raw_li = (parsed.get("linkedin_url") or "").strip()
                        if "linkedin.com/in/" in raw_li.lower() and "google.com/" not in raw_li.lower():
                            candidate["decision_maker_linkedin"] = raw_li
                        elif allowed_li:
                            candidate["decision_maker_linkedin"] = allowed_li[0]
                except Exception:
                    pass

        # 3. GetProspect email lookup if we have buyer name but no verified email yet
        if candidate["decision_maker_name"] and not candidate["decision_maker_email"]:
            gp = await getprospect_find_email(
                candidate["decision_maker_name"],
                domain=domain,
                company_name=company_name,
            )
            if gp.get("email"):
                candidate["decision_maker_email"] = gp["email"]
                api_verified_email = True

        # 4. Live SMTP + Catch-All Probe (or strict non-catch-all pattern check as final fallback)
        if candidate["decision_maker_email"]:
            ok, status = await verify_email_smtp_deliverability(
                candidate["decision_maker_email"],
                allow_catch_all=api_verified_email,
            )
            candidate["email_verified"] = ok
            candidate["email_verification_status"] = status
            return candidate

        parts = re.sub(r"[^a-zA-Z\s-]", "", candidate["decision_maker_name"]).lower().split()
        if len(parts) >= 2:
            first, last = parts[0], parts[-1]
            for guess in (f"{first}@{domain}", f"{first}.{last}@{domain}", f"{first[0]}{last}@{domain}"):
                ok, status = await verify_email_smtp_deliverability(guess, allow_catch_all=False)
                if ok and status == "smtp_verified":
                    candidate["decision_maker_email"] = guess
                    candidate["email_verified"] = True
                    candidate["email_verification_status"] = "smtp_verified_pattern"
                    return candidate

        return candidate


mesh_llm = MeshLLMClient()
signal_search = LiveSignalSearchClient()
buyer_verifier = BuyerVerificationClient()


# ---------------------------------------------------------------------------
# LangGraph Nodes
# ---------------------------------------------------------------------------

async def client_brain_node(state: SDRGraphState) -> dict[str, Any]:
    """Node 0: Ingests client URL + ICP prompt into a strict qualification/disqualification spec."""
    site_text, _, _ = await scrape_url_text_async(state["client_url"], max_chars=3500)
    search_hits = await signal_search.search_recent(
        f'site:{state["client_url"]} OR "{state["client_url"]}"',
        mission_id=state["mission_id"],
        max_results=4,
        recency_days=365,
    )
    system_prompt = (
        f"{UNTRUSTED_DATA_SYSTEM_RULE}\n"
        "You are a B2B GTM Architect. Return JSON with keys: "
        "company_name, domain, product_summary, required_tech_or_connectors (list), "
        "target_icp, hard_disqualifiers (list), buyer_titles (list), discovery_queries (list of 5 web queries)."
    )
    user_prompt = (
        f"Client URL: {state['client_url']}\n"
        f"Founder ICP Prompt: {state['client_icp_prompt']}\n"
        f"Homepage Text: {wrap_untrusted(site_text, 3500)}\n"
        f"Search Context: {wrap_untrusted(json.dumps(search_hits), 3000)}"
    )
    raw = await mesh_llm.complete_json(
        state["mission_id"],
        "orchestrator",
        system_prompt,
        user_prompt,
        max_cost_usd=state["max_cost_usd"],
    )
    brain_domain, _ = normalize_target_domain(raw.get("domain") or state["client_url"])
    raw["domain"] = brain_domain or state["client_url"]
    brain = ClientBrainSpec(**raw)
    save_v2_mission(
        state["mission_id"],
        state["client_url"],
        state["client_icp_prompt"],
        brain.model_dump_json(),
        state["mode"],
    )

    return {
        "client_brain": brain.model_dump(),
        "total_cost_usd": _get_mission_cost(state["mission_id"]),
        "status_events": state["status_events"] + [
            {"stage": "client_brain", "message": f"Built ICP & disqualifier spec for {brain.company_name}"}
        ],
    }


async def supervisor_node(state: SDRGraphState) -> dict[str, Any]:
    """Node 1: Head Orchestrator pops unseen CSV domains OR runs autonomous web discovery."""
    seen = set(state["seen_domains"])
    brain = ClientBrainSpec(**state["client_brain"])
    batch_size = 5 if state["mode"] == "demo_3" else 8

    remaining_csv = [
        d for d in state["uploaded_domains"]
        if d not in seen and _is_valid_company_domain(d, brain.domain)
    ]
    if remaining_csv:
        next_batch = remaining_csv[:batch_size]
    else:
        query_idx = state["iteration"] % max(len(brain.discovery_queries), 1)
        query = (
            brain.discovery_queries[query_idx]
            if brain.discovery_queries
            else f"{brain.target_icp} hiring OR launched"
        )
        hits = await signal_search.search_recent(
            query,
            mission_id=state["mission_id"],
            max_results=10,
            recency_days=30,
        )
        extract_prompt = (
            f"{UNTRUSTED_DATA_SYSTEM_RULE}\n"
            "Extract up to 8 unique B2B target company root domains (example.com) from these search results "
            "that fit the ICP and are NOT in Excluded. Never return directories, social sites, or blogs. "
            "Return JSON: {\"domains\": [\"example.com\"]}."
        )
        extracted = await mesh_llm.complete_json(
            state["mission_id"],
            "orchestrator",
            extract_prompt,
            f"ICP: {brain.target_icp}\nExcluded: {sorted(seen)[:60]}\n"
            f"Results: {wrap_untrusted(json.dumps(hits), 5000)}",
            max_cost_usd=state["max_cost_usd"],
        )
        cleaned_domains: list[str] = []
        for raw_d in extracted.get("domains", []):
            norm_d, _ = normalize_target_domain(str(raw_d))
            if norm_d and norm_d not in seen and norm_d not in cleaned_domains and _is_valid_company_domain(norm_d, brain.domain):
                cleaned_domains.append(norm_d)
        next_batch = cleaned_domains[:batch_size]

    return {
        "current_batch": next_batch,
        "seen_domains": list(seen.union(next_batch)),
        "iteration": state["iteration"] + 1,
        "total_cost_usd": _get_mission_cost(state["mission_id"]),
        "status_events": state["status_events"] + [
            {"stage": "supervisor", "message": f"Iteration {state['iteration'] + 1}: dispatching {len(next_batch)} parallel scouts"}
        ],
    }


async def _scout_single_domain(
    mission_id: str,
    domain: str,
    brain: ClientBrainSpec,
    max_cost_usd: float,
) -> dict[str, Any]:
    """Parallel Worker: free homepage scrape + <30d live triggers + buyer/SMTP verification."""
    site_text, _, final_site_url = await scrape_url_text_async(domain, max_chars=3500)
    final_host, _ = normalize_target_domain(final_site_url)
    effective_domain = final_host or domain
    brand_stem = effective_domain.split(".")[0]

    signal_hits, news_hits, site_hits = await asyncio.gather(
        signal_search.search_recent(
            f'"{effective_domain}" OR "{brand_stem}" hiring OR BDR OR SDR OR careers OR funding',
            mission_id=mission_id,
            max_results=5,
            recency_days=30,
        ),
        signal_search.search_recent(
            f'site:jobs.ashbyhq.com OR site:boards.greenhouse.io OR site:jobs.lever.co "{brand_stem}"',
            mission_id=mission_id,
            max_results=4,
            recency_days=30,
        ),
        signal_search.search_recent(
            f"site:{effective_domain}",
            mission_id=mission_id,
            max_results=3,
            recency_days=365,
        ),
    )
    all_signal_hits = signal_hits + [h for h in news_hits if h["url"] not in {s["url"] for s in signal_hits}]

    buyer_task = buyer_verifier.find_and_verify_buyer(
        mission_id=mission_id,
        domain=effective_domain,
        company_name=brand_stem,
        titles=brain.buyer_titles,
        team_context=site_text,
    )

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    worker_sys = (
        f"{UNTRUSTED_DATA_SYSTEM_RULE}\n"
        f"Today is {today_str}. Extract candidate intelligence as strict JSON with keys: "
        "company_name, domain, website_summary, signals (list of "
        "{signal_type, summary, evidence_quote, source_url, published_date, days_old}). "
        "CRITICAL: Copy `evidence_quote` as an EXACT verbatim substring (at least 6 words) from the "
        "provided text, use a real `source_url` from the results, and reject `/case-study`, `/clients`, or pre-2026 articles. "
        "If no exact `published_date` is shown on an active careers/ATS page, copy `published_date` as empty string `\"\"`."
    )
    worker_user = (
        f"Domain: {effective_domain} (requested: {domain})\n"
        f"Live Homepage ({final_site_url}): {wrap_untrusted(site_text, 2500)}\n"
        f"Site Search: {wrap_untrusted(json.dumps(site_hits), 2500)}\n"
        f"Recent <30d Signals & ATS: {wrap_untrusted(json.dumps(all_signal_hits), 4500)}"
    )
    parsed, buyer = await asyncio.gather(
        mesh_llm.complete_json(
            mission_id,
            "worker",
            worker_sys,
            worker_user,
            max_cost_usd=max_cost_usd,
        ),
        buyer_task,
    )

    allowed_urls = [r["url"] for r in (all_signal_hits + site_hits) if r.get("url")]
    if final_site_url and not is_client_proof_url(final_site_url):
        allowed_urls.append(final_site_url)
    corpus_texts = [site_text] + [r.get("content", "") for r in (all_signal_hits + site_hits)]

    raw_signals: list[BuyingSignal] = []
    for s in parsed.get("signals", []):
        if isinstance(s, dict) and s.get("source_url"):
            try:
                raw_signals.append(BuyingSignal(**s))
            except Exception:
                continue
    verified_signals = verify_signals_deterministically(raw_signals, allowed_urls, corpus_texts)

    candidate = CandidateLead(
        company_name=(parsed.get("company_name") or brand_stem).strip(),
        domain=effective_domain,
        website_summary=(parsed.get("website_summary") or site_text[:500]).strip(),
        signals=verified_signals,
        decision_maker_name=buyer.get("decision_maker_name", ""),
        decision_maker_title=buyer.get("decision_maker_title", ""),
        decision_maker_linkedin=buyer.get("decision_maker_linkedin", ""),
        decision_maker_email=buyer.get("decision_maker_email", ""),
        email_verified=bool(buyer.get("email_verified", False)),
        email_verification_status=buyer.get("email_verification_status", ""),
    )
    return candidate.model_dump()


async def parallel_workers_node(state: SDRGraphState) -> dict[str, Any]:
    """Node 2: Fan-out concurrent worker subagents across current_batch."""
    if not state["current_batch"]:
        return {
            "scouted_candidates": [],
            "status_events": state["status_events"] + [
                {"stage": "workers", "message": "No new candidate domains returned this iteration"}
            ],
        }

    brain = ClientBrainSpec(**state["client_brain"])
    tasks = [
        _scout_single_domain(state["mission_id"], domain, brain, state["max_cost_usd"])
        for domain in state["current_batch"]
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    budget_hit = any(isinstance(r, MissionBudgetExceeded) for r in results)
    scouted: list[dict[str, Any]] = []
    events = list(state["status_events"])
    for dom, res in zip(state["current_batch"], results):
        if isinstance(res, dict):
            scouted.append(res)
        elif isinstance(res, Exception) and not isinstance(res, MissionBudgetExceeded):
            logger.warning("Worker scout failed for %s: %s", dom, res)
            events.append({"stage": "worker_error", "domain": dom, "error": str(res)})

    events.append({"stage": "workers", "message": f"Scouted {len(scouted)} companies; handing off to Adversarial Verifier"})
    return {
        "scouted_candidates": scouted,
        "budget_exhausted": budget_hit,
        "total_cost_usd": _get_mission_cost(state["mission_id"]),
        "status_events": events,
    }


async def adversarial_verifier_node(state: SDRGraphState) -> dict[str, Any]:
    """Node 3: Cross-family Critic enforcing ICP fit, verbatim <30d URL, SMTP buyer & <=65w copy."""
    brain = ClientBrainSpec(**state["client_brain"])
    new_verified = list(state["verified_leads"])
    new_rejected = list(state["rejected_leads"])
    events = list(state["status_events"])
    budget_hit = bool(state.get("budget_exhausted"))

    def _reject(cand: CandidateLead, gate: RejectedLead.__annotations__["failed_gate"] | str, reason: str) -> None:
        rej = RejectedLead(
            company_name=cand.company_name,
            domain=cand.domain,
            failed_gate=gate,  # type: ignore[arg-type]
            reason=reason,
        )
        new_rejected.append(rej.model_dump())
        events.append({"stage": "verifier_reject", "domain": cand.domain, "reason": reason})

    for raw_cand in state["scouted_candidates"]:
        if len(new_verified) >= state["target_count"] or budget_hit:
            break

        cand = CandidateLead(**raw_cand)

        if not cand.signals:
            _reject(
                cand,
                "STALE_OR_MISSING_SIGNAL",
                "No verbatim-verified <30-day trigger signal with a grounded non-case-study URL.",
            )
            continue

        if not cand.email_verified or not cand.decision_maker_email:
            _reject(
                cand,
                "UNVERIFIED_BUYER",
                f"Decision maker email failed verification ({cand.email_verification_status or 'not found'}).",
            )
            continue

        critic_sys = (
            f"{UNTRUSTED_DATA_SYSTEM_RULE}\n"
            "You are a ruthless B2B Lead Auditor. Your job is to DISQUALIFY weak fits.\n"
            "Reject if the company sells consulting/agency/SaaS competing with the client, lacks required "
            "tech/connectors, violates hard_disqualifiers, or if the buyer is a board advisor/non-operational.\n"
            "If PASS, output strict JSON:\n"
            "{verdict: 'PASS'|'FAIL', reject_reason, priority_tier: 'P1'|'P2', why_picked (1 factual sentence), "
            "email_1_subject (lowercase, 3-6 words), email_1_body (<=60 words, plain text, singular 'I' NEVER 'we', "
            "NO links, NO pricing, NO em dashes or '!', ends with low-friction question), "
            "linkedin_note (<=260 chars, singular 'I' NEVER 'we', NO em dashes or '!')}."
        )
        critic_user = (
            f"Client Brain: {brain.model_dump_json()}\n"
            f"Candidate: {wrap_untrusted(cand.model_dump_json(), 5000)}"
        )
        try:
            audit = await mesh_llm.complete_json(
                state["mission_id"],
                "verifier",
                critic_sys,
                critic_user,
                max_cost_usd=state["max_cost_usd"],
                temperature=0.0,
            )
        except MissionBudgetExceeded:
            budget_hit = True
            events.append({"stage": "budget_stop", "message": "Stopped mission cleanly at spend cap."})
            break

        if audit.get("verdict") != "PASS":
            _reject(cand, "ICP_MISMATCH", audit.get("reject_reason") or "Failed adversarial ICP audit.")
            continue

        subj = (audit.get("email_1_subject") or "").strip()
        body = (audit.get("email_1_body") or "").strip()
        li_note = (audit.get("linkedin_note") or "").strip()
        why = (audit.get("why_picked") or "").replace("\u2014", ", ").replace("--", ", ").strip()

        ok_copy, violations = validate_v2_outbound_copy(subj, body, li_note)
        if not ok_copy:
            repair_sys = (
                "Rewrite ONLY email_1_subject, email_1_body, and linkedin_note as JSON to fix EVERY violation. "
                "Hard constraints: email_1_body <= 58 words, singular 'I' never 'we/our', zero links, zero pricing, "
                "zero '!', zero em dashes or '--'. linkedin_note <= 260 chars."
            )
            repair_user = (
                f"Violations: {violations}\n"
                f"Original JSON: {json.dumps({'email_1_subject': subj, 'email_1_body': body, 'linkedin_note': li_note})}"
            )
            try:
                repaired = await mesh_llm.complete_json(
                    state["mission_id"],
                    "verifier",
                    repair_sys,
                    repair_user,
                    max_cost_usd=state["max_cost_usd"],
                    temperature=0.0,
                )
                subj = (repaired.get("email_1_subject") or subj).strip()
                body = (repaired.get("email_1_body") or body).strip()
                li_note = (repaired.get("linkedin_note") or li_note).strip()
                ok_copy, violations = validate_v2_outbound_copy(subj, body, li_note)
            except MissionBudgetExceeded:
                budget_hit = True
                break

        if not ok_copy:
            _reject(cand, "COPY_NONCOMPLIANT", f"Failed copy rules after retry: {'; '.join(violations)}")
            continue

        verified = VerifiedLead(
            **cand.model_dump(),
            priority_tier="P1" if audit.get("priority_tier") == "P1" else "P2",
            why_picked=why,
            email_1_subject=subj,
            email_1_body=body,
            linkedin_note=li_note,
        )
        save_verified_prospect(state["mission_id"], verified)
        new_verified.append(verified.model_dump())
        events.append({"stage": "lead_verified", "lead": verified.model_dump()})

    return {
        "verified_leads": new_verified,
        "rejected_leads": new_rejected,
        "budget_exhausted": budget_hit,
        "total_cost_usd": _get_mission_cost(state["mission_id"]),
        "status_events": events,
    }


def route_after_verification(state: SDRGraphState) -> str:
    """Keep scouting replacements until target_count, max_iterations, or spend cap is hit."""
    if state.get("budget_exhausted"):
        return END
    if len(state["verified_leads"]) >= state["target_count"]:
        return END
    if state["iteration"] >= state["max_iterations"]:
        return END
    return "supervisor"


def build_sdr_graph():
    graph = StateGraph(SDRGraphState)
    graph.add_node("client_brain", client_brain_node)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("workers", parallel_workers_node)
    graph.add_node("verifier", adversarial_verifier_node)

    graph.set_entry_point("client_brain")
    graph.add_edge("client_brain", "supervisor")
    graph.add_edge("supervisor", "workers")
    graph.add_edge("workers", "verifier")
    graph.add_conditional_edges("verifier", route_after_verification, {"supervisor": "supervisor", END: END})
    return graph.compile()


sdr_graph = build_sdr_graph()


# ---------------------------------------------------------------------------
# FastAPI Router + Standalone App
# ---------------------------------------------------------------------------

v2_router = APIRouter(prefix="/api/v2", tags=["ai-sdr-v2"])


def _initial_state(req: MissionRequest) -> SDRGraphState:
    settings = get_settings()
    cleaned_uploads: list[str] = []
    for raw_d in req.uploaded_domains:
        host, _ = normalize_target_domain(raw_d)
        if host and host not in cleaned_uploads:
            cleaned_uploads.append(host)

    return {
        "mission_id": str(uuid.uuid4()),
        "client_url": req.client_url.strip(),
        "client_icp_prompt": req.client_icp_prompt.strip(),
        "mode": req.mode,
        "target_count": 3 if req.mode == "demo_3" else 30,
        "max_cost_usd": req.max_cost_usd if req.max_cost_usd is not None else max(settings.max_mission_cost_usd, 1.0),
        "total_cost_usd": 0.0,
        "budget_exhausted": False,
        "uploaded_domains": cleaned_uploads,
        "seen_domains": [],
        "client_brain": None,
        "current_batch": [],
        "scouted_candidates": [],
        "verified_leads": [],
        "rejected_leads": [],
        "iteration": 0,
        "max_iterations": req.max_iterations,
        "status_events": [],
    }


@v2_router.post("/missions/demo-stream")
async def run_live_demo_stream(req: MissionRequest) -> StreamingResponse:
    """SSE endpoint for Live Demo Mode: streams LangGraph progress and verified P1 lead cards."""
    if not get_settings().mesh_api_key:
        raise HTTPException(status_code=500, detail="MESH_API_KEY is not configured.")
    init_v2_db()
    init_state = _initial_state(req)

    async def event_stream() -> AsyncGenerator[str, None]:
        emitted_events = 0
        try:
            async for update in sdr_graph.astream(init_state, stream_mode="values"):
                events = update.get("status_events", [])
                for ev in events[emitted_events:]:
                    yield f"data: {json.dumps(ev)}\n\n"
                emitted_events = len(events)
        except Exception as exc:
            yield f"data: {json.dumps({'stage': 'error', 'message': str(exc)})}\n\n"
        finally:
            yield f"data: {json.dumps({'stage': 'complete', 'mission_id': init_state['mission_id'], 'total_cost_usd': _get_mission_cost(init_state['mission_id'])})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@v2_router.post("/missions/run")
async def run_mission_sync(req: MissionRequest) -> dict[str, Any]:
    """Run LangGraph mission synchronously and return verified/rejected leads plus cost."""
    if not get_settings().mesh_api_key:
        raise HTTPException(status_code=500, detail="MESH_API_KEY is not configured.")
    init_v2_db()
    final_state = await sdr_graph.ainvoke(_initial_state(req))
    return {
        "mission_id": final_state["mission_id"],
        "verified_count": len(final_state["verified_leads"]),
        "rejected_count": len(final_state["rejected_leads"]),
        "total_cost_usd": _get_mission_cost(final_state["mission_id"]),
        "verified_leads": final_state["verified_leads"],
        "rejected_leads": final_state["rejected_leads"],
    }


@v2_router.get("/missions/{mission_id}")
def get_v2_mission(mission_id: str) -> dict[str, Any]:
    init_v2_db()
    detail = get_v2_mission_detail(mission_id)
    if not detail:
        raise HTTPException(status_code=404, detail="v2 mission not found")
    return detail


@asynccontextmanager
async def _standalone_lifespan(_: FastAPI):
    init_v2_db()
    yield


app = FastAPI(
    title="Seshank AI Labs — AI SDR Employee v2 (LangGraph)",
    lifespan=_standalone_lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(v2_router)
