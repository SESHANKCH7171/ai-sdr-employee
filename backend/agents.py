"""Async AI SDR agents powered by Mesh API with tiered routing and deterministic guardrails."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from openai import AsyncOpenAI
from pydantic import BaseModel

from .config import BASE_DIR, get_settings
from .guardrails import (
    UNTRUSTED_DATA_SYSTEM_RULE,
    is_client_claim_misattribution,
    is_client_proof_url,
    sanitize_sequence_fallback,
    validate_grounded_url,
    validate_sequence_compliance,
    verify_verbatim_evidence,
    wrap_untrusted,
)
from .quota import MissionCostTracker, estimate_mesh_cost
from .schemas import (
    AccountResearch,
    ClientDNA,
    OutreachSequence,
    ReplyTriageOutput,
    Stage1AClassificationBatchResponse,
    Stage1BatchResponse,
)

MASTER_SOP_PATH = BASE_DIR / "data" / "master_sdr_sop.md"
BRAND_MEMORY_PATH = BASE_DIR / "data" / "brand_memory.json"

T = TypeVar("T", bound=BaseModel)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def normalize_target_domain(raw_target: str) -> tuple[str, str]:
    """Extract (clean_host, display_name) from either a URL, domain, or company name."""
    raw = (raw_target or "").strip()
    if not raw:
        return "", ""
    if raw.startswith(("http://", "https://")) or ("." in raw and " " not in raw):
        with_scheme = raw if raw.startswith(("http://", "https://")) else f"https://{raw}"
        host = urlparse(with_scheme).netloc.lower().removeprefix("www.").split(":")[0]
        return host, host
    return "", raw


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned


async def call_mesh_json_async(
    messages: list[dict[str, str]],
    schema_cls: type[T],
    *,
    preferred_model: str | None = None,
    cost_tracker: MissionCostTracker | None = None,
    provider_label: str = "mesh_triage",
) -> T:
    """Call Mesh API asynchronously with tiered model fallback, Pydantic v2 validation, and cost tracking."""
    settings = get_settings()
    if not settings.mesh_api_key:
        raise RuntimeError("MESH_API_KEY is not configured in environment or .env")

    if cost_tracker is not None:
        await cost_tracker.check_budget()

    client = AsyncOpenAI(
        base_url=settings.mesh_base_url,
        api_key=settings.mesh_api_key,
        timeout=45.0,
        max_retries=1,
    )
    primary = preferred_model or settings.mesh_triage_model
    models = [m for m in dict.fromkeys([primary, settings.mesh_fallback_model]) if m]
    prompt_chars = sum(len(m.get("content", "")) for m in messages)

    last_exc: Exception | None = None
    for model in models:
        try:
            resp = await client.chat.completions.create(
                model=model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.2,
                response_format={"type": "json_object"},
            )
            content = resp.choices[0].message.content or ""
            cost = estimate_mesh_cost(
                model,
                prompt_chars=prompt_chars,
                completion_chars=len(content),
                usage=getattr(resp, "usage", None),
            )
            if cost_tracker is not None:
                await cost_tracker.record_cost(provider_label, cost)
            parsed = json.loads(_strip_json_fences(content))
            return schema_cls.model_validate(parsed)
        except Exception as exc:
            last_exc = exc
            continue

    raise RuntimeError(f"All Mesh API models failed for {schema_cls.__name__}: {last_exc}")


async def scrape_url_text_async(url: str, max_chars: int = 3500) -> tuple[str, int | None, str]:
    """Fetch webpage text cleanly using httpx.AsyncClient with www->apex SSL fallback.

    Returns (clean_text, status_code_or_none, final_url).
    """
    normalized = (url or "").strip()
    if not normalized:
        return "", None, ""
    if not normalized.startswith(("http://", "https://")):
        normalized = f"https://{normalized}"

    candidates = [normalized]
    if "://www." in normalized:
        candidates.append(normalized.replace("://www.", "://", 1))

    last_err = ""
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.8"},
        timeout=12.0,
        follow_redirects=True,
    ) as client:
        for candidate in candidates:
            try:
                resp = await client.get(candidate)
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code}"
                    if candidate == candidates[-1]:
                        return "", resp.status_code, str(resp.url)
                    continue
                soup = BeautifulSoup(resp.text, "html.parser")
                for tag in soup(["script", "style", "noscript", "svg"]):
                    tag.decompose()
                lines = [
                    line.strip()
                    for line in soup.get_text(separator="\n", strip=True).splitlines()
                    if line.strip()
                ]
                text = "\n".join(lines)[:max_chars]
                return text, resp.status_code, str(resp.url)
            except Exception as exc:
                last_err = str(exc)

    return f"[Fetch skipped: {last_err}]", None, normalized


@lru_cache(maxsize=1)
def _load_master_sop() -> str:
    if MASTER_SOP_PATH.exists():
        return MASTER_SOP_PATH.read_text(encoding="utf-8")[:6000]
    return "Follow US B2B SDR best practices: concise, trigger-led, personalized, zero fluff."


class ClientDNAAgent:
    """Loads perpetual brand_memory.json for seshankailabs.com or scrapes client website."""

    def _load_matching_brand_memory(self, client_url: str) -> ClientDNA | None:
        if not BRAND_MEMORY_PATH.exists():
            return None
        try:
            data = json.loads(BRAND_MEMORY_PATH.read_text(encoding="utf-8"))
            mem_host = re.sub(r"^https?://(www\.)?", "", (data.get("site_url") or "").lower()).split("/")[0]
            req_host = re.sub(r"^https?://(www\.)?", "", client_url.strip().lower()).split("/")[0]
            if mem_host and req_host and mem_host == req_host and isinstance(data.get("client_dna"), dict):
                return ClientDNA.model_validate(data["client_dna"])
        except Exception:
            return None
        return None

    async def run(
        self,
        client_url: str,
        client_name: str | None = None,
        cost_tracker: MissionCostTracker | None = None,
    ) -> ClientDNA:
        cached = self._load_matching_brand_memory(client_url)
        if cached is not None:
            return cached

        page_text, _, _ = await scrape_url_text_async(client_url, max_chars=3500)
        fenced = wrap_untrusted(page_text, max_chars=3500)
        prompt = (
            f"Analyze this client website ({client_url}, name: {client_name or 'unknown'}) and return a JSON object "
            "with exact keys:\n"
            '- "product_summary": string (2-3 crisp sentences describing what the product does)\n'
            '- "core_value_prop": string (primary measurable business outcome)\n'
            '- "target_buyer_titles": array of 3-5 buyer job titles\n'
            '- "proof_points": array of 2-4 concrete proof points, metrics, or customer outcomes\n\n'
            f"Website content:\n{fenced}"
        )
        return await call_mesh_json_async(
            messages=[
                {
                    "role": "system",
                    "content": f"You are a B2B product marketing analyst. {UNTRUSTED_DATA_SYSTEM_RULE} Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            schema_cls=ClientDNA,
            cost_tracker=cost_tracker,
            provider_label="mesh_triage",
        )


class BusinessModelClassifierAgent:
    """Stage 1A Gate: Classifies every domain BEFORE ICP scoring as BUYER, CONSULTING_COMPETITOR, or SAAS_COMPETITOR."""

    async def run(
        self,
        batch: list[dict[str, Any]],
        client_dna: ClientDNA,
        icp_description: str,
        cost_tracker: MissionCostTracker | None = None,
    ) -> Stage1AClassificationBatchResponse:
        settings = get_settings()
        serialized = [
            {
                "company_name": item["company_name"],
                "domain": item.get("domain", ""),
                "industry": item.get("industry", ""),
                "title": item.get("title", ""),
                "context_snippet": (item.get("context_text") or "")[:1200],
            }
            for item in batch
        ]
        fenced = wrap_untrusted(json.dumps(serialized, indent=2), max_chars=16000)

        prompt = (
            f"Classify the business model of these {len(batch)} companies BEFORE ICP scoring.\n\n"
            f"Client DNA: {client_dna.model_dump_json()}\n"
            f"Target ICP Description: {icp_description or 'Match Client DNA target buyers.'}\n\n"
            "Classify EACH company into ONE exact category:\n"
            '- "CONSULTING_COMPETITOR": Sells data engineering, custom BI/SQL consulting, analytics dev hours, '
            "fractional data teams, data warehousing implementation, or custom analytics/AI agency services "
            "(e.g., firms like Nashville Analytics, Scalesology, or analytics consultancies).\n"
            '- "SAAS_COMPETITOR": Sells a self-serve BI, analytics, SQL, or AI data-query SaaS product competing directly with the client.\n'
            '- "BUYER": Operating B2B company that consumes analytics/BI/software for its own business (not selling competing analytics/engineering services or BI SaaS).\n\n'
            "Return strict JSON: {\"items\": [{\"company_name\": ..., \"domain\": ..., \"business_model\": \"BUYER\"|\"CONSULTING_COMPETITOR\"|\"SAAS_COMPETITOR\", \"classification_reason\": ...}]}.\n\n"
            f"Accounts Data:\n{fenced}"
        )
        return await call_mesh_json_async(
            messages=[
                {
                    "role": "system",
                    "content": f"You are a strict B2B business-model classifier. {UNTRUSTED_DATA_SYSTEM_RULE} Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            schema_cls=Stage1AClassificationBatchResponse,
            preferred_model=settings.mesh_triage_model,
            cost_tracker=cost_tracker,
            provider_label="mesh_triage",
        )


class BatchTriageAgent:
    """Stage 1B: Scores BUYER leads per Mesh call with verbatim evidence & source URL grounding."""

    async def run(
        self,
        batch: list[dict[str, Any]],
        client_dna: ClientDNA,
        icp_description: str,
        cost_tracker: MissionCostTracker | None = None,
    ) -> Stage1BatchResponse:
        settings = get_settings()
        serialized = [
            {
                "company_name": item["company_name"],
                "domain": item.get("domain", ""),
                "source_url": item.get("source_url") or (f"https://{item['domain']}" if item.get("domain") else ""),
                "contact_name": item.get("contact_name", ""),
                "title": item.get("title", ""),
                "industry": item.get("industry", ""),
                "location": item.get("location", ""),
                "context_snippet": (item.get("context_text") or "")[:1200],
            }
            for item in batch
        ]
        fenced = wrap_untrusted(json.dumps(serialized, indent=2), max_chars=16000)

        prompt = (
            f"Evaluate these {len(batch)} BUYER accounts against the Client DNA and ICP Description.\n\n"
            f"Client DNA: {client_dna.model_dump_json()}\n"
            f"Target ICP Description: {icp_description or 'Match Client DNA target buyers and pain points.'}\n\n"
            "Score EACH account using this strict 10-point rubric:\n"
            "- business_model: \"BUYER\" | \"CONSULTING_COMPETITOR\" | \"SAAS_COMPETITOR\"\n"
            "- profile_fit (0-2): company size/vertical/buyer title match\n"
            "- stack_or_need_fit (0-3): clear evidence they need the client's solution (or lack competing tool)\n"
            "- buying_signal (0-3): concrete hiring, funding, or growth trigger backed by verbatim evidence (0 if no verbatim quote+URL exists)\n"
            "- reachability (0-2): clear domain, decision-maker title, or LinkedIn/email presence\n"
            "- icp_fit_score: exact sum of the 4 sub-scores (0-10; 0 if competitor)\n"
            "- is_competitor: boolean (true if CONSULTING_COMPETITOR or SAAS_COMPETITOR)\n"
            "- disqualified_reason: string (why disqualified if is_competitor or score < 7, else empty)\n"
            '- evidence_quote: string (REQUIRED exact verbatim sentence copied word-for-word from context_snippet; empty if none)\n'
            '- trigger_source_url: string (REQUIRED exact source_url from input where evidence_quote came from)\n'
            '- why_this_lead: string (1 factual sentence grounded in evidence_quote; never invent "Founded in 2024")\n'
            "- target_persona_title: string (best buyer title)\n\n"
            "CRITICAL ANTI-HALLUCINATION RULES:\n"
            "1. Every buying trigger / evidence claim MUST cite an exact verbatim sentence in `evidence_quote` plus `trigger_source_url`.\n"
            "2. REJECT any revenue, ROI, ROAS, pipeline, or growth claim scraped from `/case-study` or `/clients` pages—NEVER attribute a client's results to the agency itself.\n\n"
            "Return strict JSON: {\"items\": [ ...one object per company in same order... ]}.\n\n"
            f"Accounts Data:\n{fenced}"
        )
        return await call_mesh_json_async(
            messages=[
                {
                    "role": "system",
                    "content": f"You are a disciplined B2B revenue triage analyst. {UNTRUSTED_DATA_SYSTEM_RULE} Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            schema_cls=Stage1BatchResponse,
            preferred_model=settings.mesh_triage_model,
            cost_tracker=cost_tracker,
            provider_label="mesh_triage",
        )


class AccountResearchAgent:
    """Stage 2: Evaluates homepage + search waterfall results with Grounded URL & Verbatim Evidence Gates."""

    async def run(
        self,
        lead: dict[str, Any],
        client_dna: ClientDNA,
        icp_description: str,
        homepage_text: str,
        search_results: list[dict[str, str]],
        allowed_urls: list[str],
        cost_tracker: MissionCostTracker | None = None,
    ) -> AccountResearch:
        settings = get_settings()
        clean_allowed_urls = [u for u in allowed_urls if not is_client_proof_url(u)]
        clean_search_results = [r for r in search_results if not is_client_proof_url(r.get("url", ""))]

        fenced_homepage = wrap_untrusted(homepage_text, max_chars=3500)
        fenced_csv = wrap_untrusted(lead.get("context_text", ""), max_chars=2500)
        fenced_search = wrap_untrusted(json.dumps(clean_search_results, indent=2), max_chars=3500)

        prompt = (
            f"Deeply verify target account '{lead['company_name']}' (domain: '{lead.get('domain', '')}').\n"
            f"Client DNA: {client_dna.model_dump_json()}\n"
            f"Target ICP Description: {icp_description or 'Match Client DNA'}\n"
            f"Stage 1 Sub-Scores: profile={lead.get('profile_fit', 0)}, stack={lead.get('stack_or_need_fit', 0)}, "
            f"signal={lead.get('buying_signal', 0)}, reachability={lead.get('reachability', 0)}\n\n"
            f"Homepage & About Scrape:\n{fenced_homepage}\n\n"
            f"CSV / Hiring Context:\n{fenced_csv}\n\n"
            f"Live Search Results:\n{fenced_search}\n\n"
            "CRITICAL ANTI-HALLUCINATION RULES:\n"
            "1. Classify `business_model` as BUYER, CONSULTING_COMPETITOR (sells data engineering, custom BI/SQL, or analytics dev hours), or SAAS_COMPETITOR. Set `is_competitor=true` and `icp_fit_score=0` for any competitor.\n"
            "2. NEVER extract or attribute revenue/growth claims from `/case-study` or `/clients` pages as the agency's own growth.\n"
            "3. `evidence_quote` MUST be an exact verbatim sentence copied word-for-word from the provided text above.\n\n"
            "Return strict JSON with exact keys:\n"
            '- "company_name": string\n'
            '- "domain": string (clean root domain e.g. "vic.ai")\n'
            '- "business_model": "BUYER" | "CONSULTING_COMPETITOR" | "SAAS_COMPETITOR"\n'
            '- "profile_fit": integer 0-2\n'
            '- "stack_or_need_fit": integer 0-3\n'
            '- "buying_signal": integer 0-3\n'
            '- "reachability": integer 0-2\n'
            '- "icp_fit_score": integer 0-10 (0 if is_competitor is true)\n'
            '- "is_competitor": boolean (true if CONSULTING_COMPETITOR or SAAS_COMPETITOR)\n'
            '- "disqualified_reason": string\n'
            '- "evidence_quote": string (exact verbatim sentence from provided text)\n'
            '- "why_this_lead": string (factual evidence grounded in evidence_quote)\n'
            '- "fit_reasoning": string\n'
            '- "verified_buying_trigger": string (specific observable trigger backed by evidence_quote; never generic "Founded in 2024")\n'
            '- "trigger_source_url": string (MUST be copied verbatim from one of these allowed URLs: '
            f"{json.dumps(clean_allowed_urls[:10])})\n"
            '- "likely_pain_point": string\n'
            '- "recommended_angle": string\n'
            '- "target_persona_title": string\n'
        )
        research = await call_mesh_json_async(
            messages=[
                {
                    "role": "system",
                    "content": f"You are a senior B2B account researcher. {UNTRUSTED_DATA_SYSTEM_RULE} Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            schema_cls=AccountResearch,
            preferred_model=settings.mesh_triage_model,
            cost_tracker=cost_tracker,
            provider_label="mesh_triage",
        )

        # Hard business-model + competitor override
        if research.business_model in ("CONSULTING_COMPETITOR", "SAAS_COMPETITOR") or research.is_competitor:
            research.is_competitor = True
            research.icp_fit_score = 0
            if not research.disqualified_reason:
                research.disqualified_reason = f"Disqualified as {research.business_model}"

        # Hard Verbatim Evidence & /case-study /clients Gate
        corpus_texts = [
            homepage_text,
            lead.get("context_text", ""),
            *(r.get("snippet", "") for r in clean_search_results),
        ]
        ev_ok, grounded_url, _ = verify_verbatim_evidence(
            research.evidence_quote,
            research.trigger_source_url,
            corpus_texts,
            clean_allowed_urls,
        )
        if not grounded_url:
            grounded_url, url_unverified = validate_grounded_url(research.trigger_source_url, clean_allowed_urls)
        else:
            url_unverified = False

        if is_client_claim_misattribution(research.verified_buying_trigger, research.trigger_source_url) or is_client_claim_misattribution(research.evidence_quote, research.trigger_source_url):
            research.verified_buying_trigger = ""
            research.evidence_quote = ""
            research.trigger_source_url = ""
            research.unverified_trigger = True
            research.buying_signal = 0
            if not research.is_competitor:
                research.icp_fit_score = research.profile_fit + research.stack_or_need_fit + research.reachability
        elif not ev_ok:
            research.trigger_source_url = grounded_url
            research.unverified_trigger = True
        else:
            research.trigger_source_url = grounded_url
            research.unverified_trigger = url_unverified

        return research


class SequenceWriterAgent:
    """Stage 3: Writes SOP-grounded outreach using MESH_WRITER_MODEL + Copy Compliance Gate."""

    async def run(
        self,
        client_dna: ClientDNA,
        research: AccountResearch,
        contact_name: str = "",
        booking_link: str = "https://cal.com/seshank-ai-labs/15min",
        cost_tracker: MissionCostTracker | None = None,
    ) -> tuple[OutreachSequence, bool, str]:
        settings = get_settings()
        sop_text = _load_master_sop()
        first_name = contact_name.strip().split()[0] if contact_name.strip() else ""

        system_prompt = (
            "You are an elite US B2B SDR copywriter. Follow this Master SDR SOP strictly:\n\n"
            f"{sop_text}\n\n"
            "STRICT COPYWRITING RULES (NON-NEGOTIABLE):\n"
            "1. NEVER output bracketed placeholders like [Founder Name], [Name], [First Name], [Company], or any [bracketed text]. "
            + (
                f'Address the recipient by their verified first name: "{first_name}".\n'
                if first_name
                else 'No individual first name is provided, so open with "Hi there," or address the company directly.\n'
            )
            + '2. Ban exclamation marks (!) and generic praise phrases like "Impressive work", "revolutionize", "synergy", "delve", "game-changer", "unlock", or "love what you\'re building". Keep copy crisp, peer-to-peer, and factual.\n'
            "3. Zero em dashes (— or --).\n\n"
            f"{UNTRUSTED_DATA_SYSTEM_RULE}\nReturn strict JSON only."
        )

        base_user_prompt = (
            f"Write a personalized multi-channel outreach sequence for {research.company_name} "
            f"(target persona: {research.target_persona_title}, first name: {first_name or 'None provided'}).\n\n"
            f"Client DNA:\n{client_dna.model_dump_json()}\n\n"
            f"Account Research:\n{wrap_untrusted(research.model_dump_json(), max_chars=3000)}\n\n"
            f"Booking link (use in Email 2/3 or LinkedIn DM if helpful, NEVER in Email 1): {booking_link}\n\n"
            "Return a JSON object with exact keys and strict limits:\n"
            '- "email_1_subject": string (<= 6 words, no exclamation marks)\n'
            '- "email_1_body": string (45-75 words MAX, cites verified_buying_trigger in sentence 1)\n'
            '- "email_2_followup": string (<= 60 words)\n'
            '- "email_3_breakup": string (<= 50 words)\n'
            '- "linkedin_connection_note": string (<= 280 chars)\n'
            '- "linkedin_dm_followup": string (<= 350 chars)\n'
        )

        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": base_user_prompt},
        ]

        seq = await call_mesh_json_async(
            messages=messages,
            schema_cls=OutreachSequence,
            preferred_model=settings.mesh_writer_model,
            cost_tracker=cost_tracker,
            provider_label="mesh_writer",
        )

        passed, violations = validate_sequence_compliance(seq)
        if not passed:
            # 1 automatic retry with exact violation feedback
            retry_messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": base_user_prompt},
                {"role": "assistant", "content": seq.model_dump_json()},
                {
                    "role": "user",
                    "content": (
                        "Your draft failed the Copy Compliance Gate with these exact violations:\n- "
                        + "\n- ".join(violations)
                        + "\nRewrite and return corrected JSON only."
                    ),
                },
            ]
            seq = await call_mesh_json_async(
                messages=retry_messages,
                schema_cls=OutreachSequence,
                preferred_model=settings.mesh_writer_model,
                cost_tracker=cost_tracker,
                provider_label="mesh_writer",
            )
            passed, violations = validate_sequence_compliance(seq)

        if not passed:
            seq = sanitize_sequence_fallback(seq)
            post_ok, post_violations = validate_sequence_compliance(seq)
            return seq, post_ok, "; ".join(post_violations) if not post_ok else "Auto-sanitized after retry"

        return seq, True, "Passed"


class ReplyTriageAgent:
    """Classifies inbound prospect replies and drafts the next response."""

    async def run(
        self,
        reply_text: str,
        prospect_name: str | None = None,
        company_name: str | None = None,
        booking_link: str = "https://cal.com/seshank-ai-labs/15min",
    ) -> ReplyTriageOutput:
        settings = get_settings()
        fenced_reply = wrap_untrusted(reply_text, max_chars=3000)
        prompt = (
            f"Prospect: {prospect_name or 'Unknown'} at {company_name or 'Unknown'}\n"
            f"Booking link: {booking_link}\n"
            f"Inbound Reply:\n{fenced_reply}\n\n"
            "Classify the reply and return a JSON object with exact keys:\n"
            '- "category": one of "INTERESTED", "SOFT_OBJECTION", "REFERRAL", "OOO", "UNSUBSCRIBE"\n'
            '- "confidence": float between 0.0 and 1.0\n'
            '- "recommended_action": string (concrete next step for the SDR/AE)\n'
            '- "crm_stage_update": string\n'
            '- "drafted_reply": string (concise reply; include the booking link when category is INTERESTED, SOFT_OBJECTION, or REFERRAL)\n'
        )
        return await call_mesh_json_async(
            messages=[
                {
                    "role": "system",
                    "content": f"You are a B2B SDR reply triage specialist. {UNTRUSTED_DATA_SYSTEM_RULE} Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            schema_cls=ReplyTriageOutput,
            preferred_model=settings.mesh_triage_model,
            provider_label="mesh_triage",
        )


logger = logging.getLogger(__name__)


async def evaluate_lead_with_jev(
    lead: dict[str, Any],
    client_dna: ClientDNA,
    icp_description: str,
    cost_tracker: MissionCostTracker | None = None,
) -> tuple[bool, str]:
    """High-recall Stage 1A bouncer via Mesh /v1/evaluate (choice + score only, never Bool).

    Returns (keep_lead, reject_reason). On any error/timeout, logs warning and keeps lead.
    """
    settings = get_settings()
    if not settings.mesh_api_key:
        return True, ""

    if cost_tracker is not None:
        await cost_tracker.check_budget()

    url = settings.mesh_base_url.rstrip("/") + "/evaluate"
    state_text = (
        f"Client Product: {client_dna.product_summary}\n"
        f"Target ICP: {icp_description or ', '.join(client_dna.target_buyer_titles)}\n\n"
        f"Lead Company: {lead.get('company_name', '')} ({lead.get('domain', '')})\n"
        f"Industry: {lead.get('industry', '')} | Location: {lead.get('location', '')}\n"
        f"Title: {lead.get('title', '')}\n"
        f"{wrap_untrusted(lead.get('context_text', ''), max_chars=2000)}"
    )
    payload = {
        "model": settings.jev_model_id,
        "state": state_text,
        "questions": {
            "competitor_check": {
                "type": "choice",
                "instructions": "Classify business model as BUYER, CONSULTING_COMPETITOR (sells data engineering, custom BI/SQL, analytics dev hours), or SAAS_COMPETITOR.",
                "criteria": {
                    "consulting_competitor": "Sells data engineering, custom BI/SQL consulting, or analytics dev hours",
                    "saas_competitor": "Sells a competing analytics/BI SaaS product",
                    "buyer": "Potential customer / end-user buyer",
                    "unclear": "Insufficient info",
                },
            },
            "icp_potential": {
                "type": "score",
                "instructions": "Score how well this lead matches the client ICP.",
                "criteria": [
                    "Irrelevant industry or wrong size",
                    "Weak match",
                    "Strong potential client matching ICP",
                    "Exact high-value ICP match",
                ],
            },
        },
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={
                    "Authorization": f"Bearer {settings.mesh_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

        usage = data.get("usage") or {}
        if cost_tracker is not None:
            in_tok = usage.get("input_tokens") or max(1, len(state_text) // 4)
            out_tok = usage.get("output_tokens") or 50
            est_cost = (in_tok / 1_000_000) * 0.05 + (out_tok / 1_000_000) * 0.20
            await cost_tracker.record_cost("mesh_jev", est_cost)

        answers = data.get("answers") or {}
        comp = answers.get("competitor_check") or {}
        icp = answers.get("icp_potential") or {}

        comp_choice = comp.get("choice", "unclear")
        comp_conf = float(comp.get("confidence") or 0.0)
        icp_score = float(icp.get("score") or 2.0)
        icp_conf = float(icp.get("confidence") or 0.0)

        if comp_choice in ("competitor", "consulting_competitor", "saas_competitor") and comp_conf >= 0.80:
            return False, f"Stage 1A Jev: High-confidence {comp_choice} ({comp_conf:.2f})"
        if icp_score < 1.2 and icp_conf >= 0.75:
            return False, f"Stage 1A Jev: Low ICP fit (score={icp_score:.2f}, conf={icp_conf:.2f})"
        return True, ""
    except Exception as exc:
        logger.warning("Jev Stage 1A fallback triggered for %s: %s", lead.get("company_name"), exc)
        return True, ""
