"""Minimum-budget 4-stage async SDR funnel with CSV auto-detection and quota waterfall."""

from __future__ import annotations

import asyncio
import csv
import io
import re
from pathlib import Path
from typing import Any

from .agents import (
    AccountResearchAgent,
    BatchTriageAgent,
    BusinessModelClassifierAgent,
    ClientDNAAgent,
    SequenceWriterAgent,
    evaluate_lead_with_jev,
    normalize_target_domain,
    scrape_url_text_async,
)
from .config import BASE_DIR, get_settings
from .database import (
    cancel_mission_job,
    insert_prospect,
    is_company_locked_or_sent,
    is_mission_cancelled,
    update_mission_dna_and_status,
    update_mission_job,
)
from .guardrails import (
    is_client_claim_misattribution,
    is_client_proof_url,
    verify_verbatim_evidence,
)
from .quota import MissionBudgetExceeded, MissionCostTracker, SearchWaterfallClient
from .schemas import AccountResearch, ClientDNA, Stage1ScoreItem

ACTIVE_MISSION_TASKS: dict[int, asyncio.Task[Any]] = {}


def cancel_active_mission(mission_id: int) -> dict[str, Any] | None:
    """Cancel an in-flight mission asyncio task and persist cancelled status."""
    task = ACTIVE_MISSION_TASKS.get(mission_id)
    if task is not None and not task.done():
        task.cancel()
    return cancel_mission_job(mission_id)

ENRICHED_CSV_PATH = BASE_DIR / "output" / "us_b2b_sdr_jds_enriched.csv"
RAW_SDR_CSV_PATH = BASE_DIR / "data" / "us-b2b-sdr-list-175.csv"

NOISE_COMPANY_KEYWORDS = (
    "staffing",
    "recruiting",
    "recruitment",
    "talent acquisition",
    "calculated hire",
    "synerfac",
    "ryzlink",
    "inficare",
    "medasource",
    "glocomms",
    "demanddrive",
    "revpilots",
    "bdpros",
    "landscaping",
    "elevator",
    "coin & gold",
    "storage scholars",
)

MEGA_CAP_COMPANIES = {
    "autodesk",
    "atlassian",
    "sprinklr",
    "allied universal",
    "airgas",
    "arcbest",
    "assa abloy",
    "assa abloy group",
    "fanuc",
    "fanuc america corporation",
    "salesforce",
    "oracle",
    "microsoft",
    "google",
    "amazon",
}

NOISE_INDUSTRY_KEYWORDS = (
    "staffing and recruiting",
    "food and beverage services",
    "facilities services",
    "construction",
    "landscaping",
)

URL_IN_TEXT_REGEX = re.compile(
    r"(?:https?://)?(?:www\.)?([a-zA-Z0-9-]+\.(?:com|io|ai|co|sa|uk|org|net))\b"
)


def _load_enriched_index() -> dict[str, dict[str, str]]:
    """Index output/us_b2b_sdr_jds_enriched.csv by job_id and lowercase company_name."""
    index: dict[str, dict[str, str]] = {}
    if not ENRICHED_CSV_PATH.exists():
        return index
    with ENRICHED_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            jid = (row.get("job_id") or "").strip()
            cname = (row.get("company_name") or "").strip().lower()
            if jid:
                index[f"id:{jid}"] = row
            if cname and f"name:{cname}" not in index:
                index[f"name:{cname}"] = row
    return index


def _load_raw_sdr_index() -> dict[str, dict[str, str]]:
    """Index data/us-b2b-sdr-list-175.csv by lowercase companyName."""
    index: dict[str, dict[str, str]] = {}
    if not RAW_SDR_CSV_PATH.exists():
        return index
    with RAW_SDR_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            cname = (row.get("companyName") or "").strip().lower()
            if cname and cname not in index:
                index[cname] = row
    return index


def _extract_domain_from_text(text: str) -> str:
    for match in URL_IN_TEXT_REGEX.finditer(text or ""):
        candidate = match.group(1).lower()
        if "linkedin.com" not in candidate and "google.com" not in candidate:
            return candidate
    return ""


def parse_uploaded_csv(csv_bytes: bytes) -> tuple[str, list[dict[str, Any]]]:
    """Auto-detect PhantomBuster Jobs CSV, Sales Nav People CSV, or MidEast Funded CSV."""
    text = csv_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = set(reader.fieldnames or [])
    rows = list(reader)

    enriched_idx = _load_enriched_index()

    # Schema 1: PhantomBuster LinkedIn Jobs CSV (us-b2b-sdr-list-175.csv)
    if {"jobId", "jobTitle", "companyName"}.issubset(headers):
        parsed: list[dict[str, Any]] = []
        for row in rows:
            company = (row.get("companyName") or "").strip()
            if not company:
                continue
            job_id = (row.get("jobId") or "").strip()
            enriched = enriched_idx.get(f"id:{job_id}") or enriched_idx.get(f"name:{company.lower()}") or {}
            job_url = (row.get("jobUrl") or enriched.get("job_url") or "").strip()
            salary = (enriched.get("salary_range") or row.get("salary") or "").strip()
            posted = (enriched.get("posted_time") or row.get("postedAt") or "").strip()
            industries = (enriched.get("industries") or "").strip()
            jd_text = (enriched.get("full_jd_text") or "").strip()

            context = (
                f"Hiring Role: {(row.get('jobTitle') or '').strip()} ({(row.get('location') or '').strip()})\n"
                f"Workplace: {(row.get('workplaceType') or '').strip()} | Posted: {posted} | Salary: {salary}\n"
                f"Insights: {(row.get('insights') or '').strip()} | Industries: {industries}\n"
                f"Job URL: {job_url}\n"
                f"{jd_text[:1500]}"
            )
            parsed.append(
                {
                    "company_name": company,
                    "domain": "",
                    "contact_name": "",
                    "title": (row.get("jobTitle") or "").strip(),
                    "industry": industries,
                    "location": (row.get("location") or "").strip(),
                    "linkedin_url": "",
                    "source_url": job_url,
                    "context_text": context,
                    "source_type": "csv",
                }
            )
        return "phantombuster_jobs", parsed

    # Schema 2: Sales Nav People CSV (bucket-1-leads - Extracted Leads.csv)
    if {"firstName", "companyName", "summary"}.issubset(headers) or {"profileUrl", "companyName", "title"}.issubset(headers):
        parsed = []
        for row in rows:
            company = (row.get("companyName") or "").strip()
            if not company:
                continue
            full_name = (
                (row.get("fullName") or "").strip()
                or f"{(row.get('firstName') or '').strip()} {(row.get('lastName') or '').strip()}".strip()
            )
            bio_blob = f"{row.get('summary') or ''}\n{row.get('titleDescription') or ''}"
            extracted_domain = _extract_domain_from_text(bio_blob)
            li_url = (row.get("defaultProfileUrl") or row.get("linkedInProfileUrl") or "").strip()
            context = (
                f"Contact: {full_name} ({(row.get('title') or '').strip()})\n"
                f"Industry: {(row.get('industry') or '').strip()} | Location: {(row.get('companyLocation') or row.get('location') or '').strip()}\n"
                f"LinkedIn: {li_url}\n"
                f"Summary: {(row.get('summary') or '')[:1200]}\n"
                f"Role Description: {(row.get('titleDescription') or '')[:800]}"
            )
            parsed.append(
                {
                    "company_name": company,
                    "domain": extracted_domain,
                    "contact_name": full_name,
                    "title": (row.get("title") or "").strip(),
                    "industry": (row.get("industry") or "").strip(),
                    "location": (row.get("companyLocation") or row.get("location") or "").strip(),
                    "linkedin_url": li_url,
                    "source_url": li_url or (f"https://{extracted_domain}" if extracted_domain else ""),
                    "context_text": context,
                    "source_type": "csv",
                }
            )
        return "sales_nav_people", parsed

    # Schema 3: MidEast Funded Startups CSV (LEADS -MidEast-total.csv)
    if {"Company_Name", "Funding_Stage", "Technical_Focus"}.issubset(headers):
        parsed = []
        for row in rows:
            company = (row.get("Company_Name") or "").strip()
            if not company:
                continue
            makers = (row.get("Key_Decision_Makers") or "").strip()
            first_maker = makers.split(",")[0].strip() if makers else ""
            if first_maker.lower() in {"executive leadership", "founding team", "executive & technical leadership"}:
                first_maker = ""
            hook = (row.get("Strategic_Pitch_Hook_For_Seshank") or "").strip()
            extracted_domain = _extract_domain_from_text(hook)
            sheet_link = (row.get("Sample_10_Lead_Sheet_Link") or "").strip()
            context = (
                f"Funding: {(row.get('Funding_Stage') or '').strip()} {(row.get('Funding_Amount_USD') or '').strip()} ({(row.get('Funding_Date') or '').strip()})\n"
                f"Location: {(row.get('Location_Hub') or '').strip()} | Investors: {(row.get('Lead_Investors') or '').strip()}\n"
                f"Focus: {(row.get('Technical_Focus') or '').strip()}\n"
                f"Decision Makers: {makers} ({(row.get('Title_Role') or '').strip()})\n"
                f"Hook: {hook}"
            )
            parsed.append(
                {
                    "company_name": company,
                    "domain": extracted_domain,
                    "contact_name": first_maker,
                    "title": (row.get("Title_Role") or "").strip(),
                    "industry": (row.get("Technical_Focus") or "").strip(),
                    "location": (row.get("Location_Hub") or "").strip(),
                    "linkedin_url": "",
                    "source_url": sheet_link or (f"https://{extracted_domain}" if extracted_domain else ""),
                    "context_text": context,
                    "source_type": "csv",
                }
            )
        return "mideast_funded", parsed

    # Schema 4: Verified Client Leads CSV (e.g. 96 LEADS - Analytics Depot - Leads.csv)
    if {"Target Company", "Verified Domain"}.issubset(headers):
        parsed = []
        for row in rows:
            company = (row.get("Target Company") or "").strip()
            if not company:
                continue
            raw_domain = (row.get("Verified Domain") or "").strip()
            dom, _ = normalize_target_domain(raw_domain)
            buyer_raw = (row.get("Operational Buyer Name & Title") or "").strip()
            if " - " in buyer_raw:
                contact_name, title = [part.strip() for part in buyer_raw.split(" - ", 1)]
            else:
                contact_name, title = buyer_raw, ""
            stack = (row.get("Pre-Trained Vertical & Connected Stack") or "").strip()
            location = (row.get("HQ Location & Timezone") or "").strip()
            li_url = (row.get("Decision Maker LinkedIn URL") or "").strip()
            company_li = (row.get("Company URL") or "").strip()
            verified_email = (row.get("Verified Email ID") or "").strip().lower()
            context = (
                f"Target Company: {company} ({raw_domain})\n"
                f"Location: {location}\n"
                f"Vertical & Tech Stack: {stack}\n"
                f"Operational Buyer: {buyer_raw}\n"
                f"LinkedIn: {li_url or company_li}\n"
                f"Verified Email: {verified_email}"
            )
            parsed.append(
                {
                    "company_name": company,
                    "domain": dom,
                    "contact_name": contact_name,
                    "title": title,
                    "industry": stack,
                    "location": location,
                    "linkedin_url": li_url,
                    "source_url": raw_domain or li_url or company_li,
                    "verified_email": verified_email,
                    "email_verification_status": "csv_verified" if verified_email else "",
                    "context_text": context,
                    "source_type": "csv",
                }
            )
        return "verified_client_leads", parsed

    # Generic fallback CSV (case-insensitive header matching)
    parsed = []
    for row in rows:
        norm_row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        company = (
            norm_row.get("company_name")
            or norm_row.get("companyname")
            or norm_row.get("target company")
            or norm_row.get("company")
            or norm_row.get("organization")
            or norm_row.get("account")
            or ""
        )
        if not company:
            continue
        raw_dom = norm_row.get("domain") or norm_row.get("verified domain") or norm_row.get("website") or ""
        dom, _ = normalize_target_domain(raw_dom)
        email_val = norm_row.get("email") or norm_row.get("verified email id") or norm_row.get("verified_email") or ""
        parsed.append(
            {
                "company_name": company,
                "domain": dom,
                "contact_name": norm_row.get("contact_name") or norm_row.get("fullname") or norm_row.get("name") or "",
                "title": norm_row.get("title") or norm_row.get("job_title") or "",
                "industry": norm_row.get("industry") or norm_row.get("industries") or "",
                "location": norm_row.get("location") or "",
                "linkedin_url": norm_row.get("linkedin_url") or "",
                "source_url": norm_row.get("job_url") or norm_row.get("source_url") or raw_dom,
                "verified_email": email_val,
                "email_verification_status": "csv_verified" if email_val else "",
                "context_text": " | ".join(f"{k}: {v}" for k, v in row.items() if v)[:1500],
                "source_type": "csv",
            }
        )
    return "generic_csv", parsed


def run_stage0_sieve(
    candidates: list[dict[str, Any]],
    excluded_companies: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Stage 0 ($0, 0 API calls): dedupe, DNC lock, exclusion filter, and bulk CSV noise filter."""
    excluded_norm = [x.strip().lower() for x in (excluded_companies or []) if x.strip()]
    enriched_idx = _load_enriched_index()
    raw_sdr_idx = _load_raw_sdr_index()

    seen_keys: set[str] = set()
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for item in candidates:
        raw_name = (item.get("company_name") or "").strip()
        if not raw_name:
            continue
        parsed_dom, _ = normalize_target_domain(raw_name)
        domain = parsed_dom or (normalize_target_domain(item.get("domain") or "")[0] if item.get("domain") else "")
        company_name = parsed_dom if raw_name.lower().startswith(("http://", "https://")) else raw_name
        dedupe_key = re.sub(r"[^a-z0-9]", "", (domain or company_name).lower())
        if not dedupe_key or dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        # Hydrate manual targets from local LinkedIn SDR datasets if matched
        if not item.get("context_text"):
            enriched = enriched_idx.get(f"name:{company_name.lower()}")
            raw_row = raw_sdr_idx.get(company_name.lower())
            if enriched:
                item["context_text"] = (
                    f"Hiring Role: {enriched.get('job_title')} ({enriched.get('location')})\n"
                    f"Posted: {enriched.get('posted_time')} | Salary: {enriched.get('salary_range')}\n"
                    f"Industries: {enriched.get('industries')}\n"
                    f"Job URL: {enriched.get('job_url')}\n"
                    f"{(enriched.get('full_jd_text') or '')[:1500]}"
                )
                item["source_url"] = enriched.get("job_url") or item.get("source_url", "")
                item["industry"] = enriched.get("industries") or item.get("industry", "")
            elif raw_row:
                item["context_text"] = (
                    f"Hiring Role: {raw_row.get('jobTitle')} ({raw_row.get('location')})\n"
                    f"Posted: {raw_row.get('postedAt')} | Salary: {raw_row.get('salary')}\n"
                    f"Workplace: {raw_row.get('workplaceType')} | Insights: {raw_row.get('insights')}\n"
                    f"Job URL: {raw_row.get('jobUrl')}"
                )
                item["source_url"] = raw_row.get("jobUrl") or item.get("source_url", "")

        # 1. Explicit exclusion check
        cname_low = company_name.lower()
        ind_low = (item.get("industry") or "").lower()
        title_low = (item.get("title") or "").lower()
        if any(ex in cname_low or (domain and ex in domain) for ex in excluded_norm):
            rejected.append({**item, "company_name": company_name, "domain": domain, "reason": "Excluded by user blacklist"})
            continue

        # 2. DNC & Dedupe lock in sdr.db
        locked, lock_reason = is_company_locked_or_sent(company_name, domain)
        if locked:
            rejected.append({**item, "company_name": company_name, "domain": domain, "reason": lock_reason})
            continue

        # 3. Bulk CSV noise filtering (only for CSV uploads, never silently drop explicit manual URLs)
        if item.get("source_type") == "csv":
            if cname_low in MEGA_CAP_COMPANIES:
                rejected.append({**item, "company_name": company_name, "domain": domain, "reason": "Stage 0: Mega-cap enterprise"})
                continue
            if any(k in cname_low or k in title_low for k in NOISE_COMPANY_KEYWORDS):
                rejected.append({**item, "company_name": company_name, "domain": domain, "reason": "Stage 0: Staffing/outsourced SDR/trade noise"})
                continue
            if any(k in ind_low for k in NOISE_INDUSTRY_KEYWORDS):
                rejected.append({**item, "company_name": company_name, "domain": domain, "reason": f"Stage 0: Non-ICP industry ({item.get('industry')})"})
                continue

        kept.append(
            {
                **item,
                "company_name": company_name,
                "domain": domain,
                "source_type": item.get("source_type") or ("url" if domain else "manual"),
            }
        )

    return kept, rejected


async def run_stage1a_business_model_gate(
    leads: list[dict[str, Any]],
    client_dna: ClientDNA,
    icp_description: str,
    *,
    classifier: BusinessModelClassifierAgent | None = None,
    cost_tracker: MissionCostTracker | None = None,
    mission_id: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Stage 1A Gate: Classify BUYER vs CONSULTING_COMPETITOR vs SAAS_COMPETITOR BEFORE ICP scoring."""
    if not leads:
        return [], []

    agent = classifier or BusinessModelClassifierAgent()
    buyers: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for idx in range(0, len(leads), 15):
        if mission_id is not None and is_mission_cancelled(mission_id):
            raise asyncio.CancelledError()
        chunk = leads[idx : idx + 15]
        res = await agent.run(chunk, client_dna, icp_description, cost_tracker=cost_tracker)
        class_map = {item.company_name.strip().lower(): item for item in res.items}

        for pos, lead in enumerate(chunk):
            c = class_map.get(lead["company_name"].strip().lower())
            if c is None and pos < len(res.items):
                c = res.items[pos]

            if c is None:
                buyers.append({**lead, "business_model": "BUYER"})
                continue

            dom = lead.get("domain") or normalize_target_domain(c.domain)[0] or c.domain
            if c.business_model in ("CONSULTING_COMPETITOR", "SAAS_COMPETITOR"):
                reason = c.classification_reason or f"Classified as {c.business_model}"
                rejected.append(
                    {
                        **lead,
                        "domain": dom,
                        "business_model": c.business_model,
                        "is_competitor": True,
                        "icp_fit_score": 0,
                        "disqualified_reason": f"Stage 1A {c.business_model}: {reason}",
                        "why_this_lead": reason,
                    }
                )
            else:
                buyers.append({**lead, "domain": dom, "business_model": "BUYER"})

        if mission_id is not None:
            update_mission_job(
                mission_id,
                stage="stage1a_business_model_gate",
                processed=min(len(leads), idx + len(chunk)),
                total=len(leads),
                estimated_cost_usd=cost_tracker.total_cost_usd if cost_tracker else 0.0,
            )

    return buyers, rejected


def apply_stage1b_grounding_gate(lead: dict[str, Any], s: Stage1ScoreItem) -> dict[str, Any]:
    """Deterministically enforce competitor check + Stage 1B verbatim quote & URL grounding."""
    dom = lead.get("domain") or normalize_target_domain(s.domain)[0] or s.domain
    is_comp = bool(s.is_competitor or s.business_model in ("CONSULTING_COMPETITOR", "SAAS_COMPETITOR"))
    profile_fit = s.profile_fit
    stack_fit = s.stack_or_need_fit
    buying_signal = 0 if is_comp else s.buying_signal
    reachability = s.reachability
    evidence_quote = (s.evidence_quote or "").strip()
    trigger_url = (s.trigger_source_url or "").strip()
    disqualified_reason = s.disqualified_reason
    why = s.why_this_lead

    if not is_comp and not lead.get("needs_stage2_search"):
        candidate_urls = [
            u
            for u in (lead.get("source_url", ""), f"https://{dom}" if dom else "")
            if u and not is_client_proof_url(u)
        ]
        ev_ok, grounded_url, ev_reason = verify_verbatim_evidence(
            evidence_quote,
            trigger_url,
            [lead.get("context_text", "")],
            candidate_urls,
        )
        misattributed = is_client_claim_misattribution(why, trigger_url)
        if not ev_ok or misattributed:
            buying_signal = 0
            evidence_quote = ""
            trigger_url = ""
            if misattributed:
                ev_reason = "Rejected claim from /case-study or /clients page"
            if ev_reason and ev_reason not in (disqualified_reason or ""):
                disqualified_reason = f"{disqualified_reason}; {ev_reason}".strip("; ")
        else:
            trigger_url = grounded_url

    score = 0 if is_comp else (profile_fit + stack_fit + buying_signal + reachability)
    # Safeguard #1: If raw URL fetch returned 403/timeout/<150 chars and NOT a competitor,
    # do NOT falsely drop it in Stage 1—pass it to Stage 2 SearchWaterfallClient!
    if lead.get("needs_stage2_search") and not is_comp and score < 7:
        score = 7
        why = why or "Passed through to Stage 2 (homepage JS-rendered or unreachable via httpx)"

    return {
        **lead,
        "domain": dom,
        "business_model": s.business_model,
        "profile_fit": profile_fit,
        "stack_or_need_fit": stack_fit,
        "buying_signal": buying_signal,
        "reachability": reachability,
        "icp_fit_score": score,
        "is_competitor": is_comp,
        "disqualified_reason": disqualified_reason,
        "why_this_lead": why,
        "evidence_quote": evidence_quote,
        "trigger_source_url": trigger_url,
        "target_persona_title": lead.get("title") or s.target_persona_title,
    }


async def execute_4stage_mission(
    mission_id: int,
    client_url: str,
    client_name: str,
    icp_description: str,
    raw_targets: list[str],
    staged_leads: list[dict[str, Any]] | None,
    excluded_companies: list[str],
    max_deep_research: int,
    booking_link: str,
    use_jev_prefilter: bool = False,
) -> None:
    """Async 4-stage funnel executed in FastAPI BackgroundTasks."""
    settings = get_settings()
    cost_tracker = MissionCostTracker(max_cost_usd=settings.max_mission_cost_usd)

    try:
        # Client DNA extraction (uses brand_memory.json fast-path for seshankailabs.com)
        update_mission_job(mission_id, status="running", stage="client_dna")
        dna_agent = ClientDNAAgent()
        client_dna: ClientDNA = await dna_agent.run(
            client_url, client_name=client_name, cost_tracker=cost_tracker
        )
        update_mission_dna_and_status(mission_id, client_dna=client_dna.model_dump(), status="running")

        # Build initial candidates from staged CSV leads or manual targets
        candidates: list[dict[str, Any]] = list(staged_leads or [])
        for target in raw_targets:
            t = target.strip()
            if t:
                candidates.append({"company_name": t})

        # Stage 0: Deterministic Python Sieve ($0)
        update_mission_job(mission_id, stage="stage0_sieve", total=len(candidates))
        kept, stage0_rejected = run_stage0_sieve(candidates, excluded_companies=excluded_companies)

        rejected_total = len(stage0_rejected)
        for rej in stage0_rejected[:50]:
            insert_prospect(
                mission_id,
                {
                    "company_name": rej["company_name"],
                    "domain": rej.get("domain", ""),
                    "icp_fit_score": 0,
                    "disqualified_reason": rej.get("reason", "Rejected in Stage 0"),
                    "why_this_lead": rej.get("reason", "Rejected in Stage 0"),
                    "fit_reasoning": rej.get("reason", ""),
                    "verified_buying_trigger": "",
                    "trigger_source_url": rej.get("source_url", ""),
                    "likely_pain_point": "",
                    "recommended_angle": "",
                    "target_persona_title": rej.get("title", ""),
                    "status": "REJECTED",
                },
            )

        if not kept:
            update_mission_dna_and_status(mission_id, status="completed")
            update_mission_job(
                mission_id,
                status="completed",
                stage="completed",
                processed=0,
                total=0,
                rejected_count=rejected_total,
                estimated_cost_usd=cost_tracker.total_cost_usd,
            )
            return

        # Stage 0.5: Free httpx homepage fetch for raw URLs / thin entries ($0)
        update_mission_job(
            mission_id,
            stage="stage0_5_homepage_fetch",
            total=len(kept),
            rejected_count=rejected_total,
        )
        sem = asyncio.Semaphore(4)

        async def _prefetch(lead: dict[str, Any]) -> dict[str, Any]:
            if lead.get("context_text"):
                return {**lead, "needs_stage2_search": False}
            dom = lead.get("domain", "")
            if not dom:
                return {**lead, "needs_stage2_search": True}
            async with sem:
                text, status_code, final_url = await scrape_url_text_async(f"https://{dom}", max_chars=3500)
            thin_or_blocked = (
                status_code is None
                or status_code >= 400
                or len(text.strip()) < 150
                or text.startswith("[Fetch skipped")
            )
            return {
                **lead,
                "context_text": text if not text.startswith("[Fetch skipped") else "",
                "source_url": final_url or f"https://{dom}",
                "needs_stage2_search": thin_or_blocked,
            }

        kept = await asyncio.gather(*[_prefetch(lead) for lead in kept])

        # Stage 1A (Part 1): Optional High-Recall Jev Bouncer (>=100 leads or UI toggle)
        if settings.enable_jev_stage1a and (len(kept) >= 100 or use_jev_prefilter):
            update_mission_job(
                mission_id,
                stage="stage1a_jev_prefilter",
                processed=0,
                total=len(kept),
                rejected_count=rejected_total,
            )
            jev_sem = asyncio.Semaphore(6)
            jev_lock = asyncio.Lock()
            jev_processed = 0

            async def _jev_gate(lead: dict[str, Any]) -> tuple[dict[str, Any], bool, str]:
                nonlocal jev_processed
                if lead.get("needs_stage2_search"):
                    return lead, True, ""
                async with jev_sem:
                    if is_mission_cancelled(mission_id):
                        raise asyncio.CancelledError()
                    keep, reason = await evaluate_lead_with_jev(
                        lead, client_dna, icp_description, cost_tracker=cost_tracker
                    )
                async with jev_lock:
                    jev_processed += 1
                    if jev_processed % 10 == 0 or jev_processed == len(kept):
                        update_mission_job(
                            mission_id,
                            stage="stage1a_jev_prefilter",
                            processed=jev_processed,
                            total=len(kept),
                            estimated_cost_usd=cost_tracker.total_cost_usd,
                        )
                return lead, keep, reason

            jev_results = await asyncio.gather(*[_jev_gate(lead) for lead in kept])
            next_kept: list[dict[str, Any]] = []
            for lead, keep, reason in jev_results:
                if keep:
                    next_kept.append(lead)
                else:
                    rejected_total += 1
                    insert_prospect(
                        mission_id,
                        {
                            "company_name": lead["company_name"],
                            "domain": lead.get("domain", ""),
                            "icp_fit_score": 0,
                            "is_competitor": "competitor" in reason.lower(),
                            "disqualified_reason": reason,
                            "why_this_lead": reason,
                            "fit_reasoning": reason,
                            "trigger_source_url": lead.get("source_url", ""),
                            "target_persona_title": lead.get("title", ""),
                            "status": "REJECTED",
                        },
                    )
            kept = next_kept

        # Stage 1A (Part 2): Mandatory Business Model Classifier Gate BEFORE ICP scoring
        update_mission_job(
            mission_id,
            stage="stage1a_business_model_gate",
            processed=0,
            total=len(kept),
            rejected_count=rejected_total,
        )
        kept, stage1a_rejected = await run_stage1a_business_model_gate(
            kept,
            client_dna,
            icp_description,
            cost_tracker=cost_tracker,
            mission_id=mission_id,
        )
        rejected_total += len(stage1a_rejected)
        for rej in stage1a_rejected[:50]:
            insert_prospect(
                mission_id,
                {
                    "company_name": rej["company_name"],
                    "domain": rej.get("domain", ""),
                    "business_model": rej.get("business_model", "CONSULTING_COMPETITOR"),
                    "icp_fit_score": 0,
                    "is_competitor": True,
                    "disqualified_reason": rej.get("disqualified_reason", "Rejected in Stage 1A"),
                    "why_this_lead": rej.get("why_this_lead", ""),
                    "fit_reasoning": rej.get("why_this_lead", ""),
                    "verified_buying_trigger": "",
                    "trigger_source_url": rej.get("source_url", ""),
                    "likely_pain_point": "",
                    "recommended_angle": "",
                    "target_persona_title": rej.get("title", ""),
                    "status": "REJECTED",
                },
            )

        # Stage 1B: Batched Triage with Verbatim Evidence Grounding (15 leads per Mesh call)
        update_mission_job(
            mission_id,
            stage="stage1_batch_triage",
            processed=0,
            total=len(kept),
            rejected_count=rejected_total,
        )
        batch_agent = BatchTriageAgent()
        scored_leads: list[dict[str, Any]] = []

        for idx in range(0, len(kept), 15):
            if is_mission_cancelled(mission_id):
                raise asyncio.CancelledError()
            chunk = kept[idx : idx + 15]
            batch_res = await batch_agent.run(
                chunk, client_dna, icp_description, cost_tracker=cost_tracker
            )
            score_map = {item.company_name.strip().lower(): item for item in batch_res.items}

            for pos, lead in enumerate(chunk):
                s = score_map.get(lead["company_name"].strip().lower())
                if s is None and pos < len(batch_res.items):
                    s = batch_res.items[pos]

                if s is None:
                    scored_leads.append({**lead, "icp_fit_score": 7 if lead.get("needs_stage2_search") else 5})
                    continue

                scored_leads.append(apply_stage1b_grounding_gate(lead, s))

            update_mission_job(
                mission_id,
                stage="stage1_batch_triage",
                processed=min(len(kept), idx + len(chunk)),
                total=len(kept),
                estimated_cost_usd=cost_tracker.total_cost_usd,
            )

        survivors = [l for l in scored_leads if not l.get("is_competitor") and l.get("icp_fit_score", 0) >= 7]
        stage1_rejected = [l for l in scored_leads if l.get("is_competitor") or l.get("icp_fit_score", 0) < 7]

        survivors.sort(key=lambda x: x.get("icp_fit_score", 0), reverse=True)
        overflow = survivors[max_deep_research:]
        survivors = survivors[:max_deep_research]

        rejected_total += len(stage1_rejected) + len(overflow)
        for rej in stage1_rejected[:50]:
            insert_prospect(
                mission_id,
                {
                    "company_name": rej["company_name"],
                    "domain": rej.get("domain", ""),
                    "business_model": rej.get("business_model", "BUYER"),
                    "icp_fit_score": rej.get("icp_fit_score", 0),
                    "profile_fit": rej.get("profile_fit", 0),
                    "stack_or_need_fit": rej.get("stack_or_need_fit", 0),
                    "buying_signal": rej.get("buying_signal", 0),
                    "reachability": rej.get("reachability", 0),
                    "is_competitor": rej.get("is_competitor", False),
                    "disqualified_reason": rej.get("disqualified_reason") or "Stage 1 score below threshold (<7)",
                    "why_this_lead": rej.get("why_this_lead", ""),
                    "evidence_quote": rej.get("evidence_quote", ""),
                    "fit_reasoning": rej.get("why_this_lead", ""),
                    "verified_buying_trigger": "",
                    "trigger_source_url": rej.get("trigger_source_url") or rej.get("source_url", ""),
                    "likely_pain_point": "",
                    "recommended_angle": "",
                    "target_persona_title": rej.get("target_persona_title", ""),
                    "status": "REJECTED",
                },
            )

        # Stage 2 + Stage 3 bounded concurrent pipeline (Semaphore(4))
        update_mission_job(
            mission_id,
            stage="stage2_3_research_and_write",
            processed=0,
            total=len(survivors),
            rejected_count=rejected_total,
            estimated_cost_usd=cost_tracker.total_cost_usd,
        )

        search_client = SearchWaterfallClient()
        research_agent = AccountResearchAgent()
        writer_agent = SequenceWriterAgent()
        progress_lock = asyncio.Lock()
        processed_count = 0

        async def _process_survivor(lead: dict[str, Any]) -> None:
            nonlocal processed_count, rejected_total
            async with sem:
                if is_mission_cancelled(mission_id):
                    raise asyncio.CancelledError()
                await cost_tracker.check_budget()

                dom = lead.get("domain", "")
                allowed_urls: list[str] = []
                if lead.get("source_url") and not is_client_proof_url(lead["source_url"]):
                    allowed_urls.append(lead["source_url"])
                if dom:
                    allowed_urls.append(f"https://{dom}")

                search_results: list[dict[str, str]] = []
                if not dom:
                    dom_hits, _ = await search_client.search(f"{lead['company_name']} official website B2B", max_results=3)
                    dom_hits = [h for h in dom_hits if not is_client_proof_url(h.get("url", ""))]
                    search_results.extend(dom_hits)
                    for h in dom_hits:
                        u = h.get("url", "")
                        if u:
                            allowed_urls.append(u)
                            if not dom and "linkedin.com" not in u:
                                dom = normalize_target_domain(u)[0]

                # Free homepage + /about scrape
                homepage_text = lead.get("context_text", "") if lead.get("source_type") == "url" else ""
                if dom and (not homepage_text or len(homepage_text) < 200):
                    home_txt, _, home_final = await scrape_url_text_async(f"https://{dom}", max_chars=2500)
                    about_txt, _, about_final = await scrape_url_text_async(f"https://{dom}/about", max_chars=1500)
                    combined = "\n".join(t for t in (home_txt, about_txt) if t and not t.startswith("[Fetch skipped"))
                    if combined:
                        homepage_text = combined[:3500]
                    for u in (home_final, about_final):
                        if u and u.startswith("http") and not is_client_proof_url(u):
                            allowed_urls.append(u)

                # Run 1 SearchWaterfall query ONLY if homepage text is thin OR external trigger missing
                if len(homepage_text.strip()) < 400 or lead.get("needs_stage2_search") or not lead.get("context_text"):
                    extra_hits, _ = await search_client.search(
                        f"{lead['company_name']} {dom} news hiring product", max_results=3
                    )
                    extra_hits = [h for h in extra_hits if not is_client_proof_url(h.get("url", ""))]
                    search_results.extend(extra_hits)
                    for h in extra_hits:
                        if h.get("url"):
                            allowed_urls.append(h["url"])

                research: AccountResearch = await research_agent.run(
                    lead={**lead, "domain": dom},
                    client_dna=client_dna,
                    icp_description=icp_description,
                    homepage_text=homepage_text,
                    search_results=search_results,
                    allowed_urls=list(dict.fromkeys(allowed_urls)),
                    cost_tracker=cost_tracker,
                )

                # Stage 3: Run SequenceWriterAgent ONLY on verified Tier-1 survivors
                if research.is_competitor or research.icp_fit_score < 7:
                    insert_prospect(
                        mission_id,
                        {
                            **research.model_dump(),
                            "contact_name": lead.get("contact_name", ""),
                            "status": "REJECTED",
                        },
                    )
                    async with progress_lock:
                        rejected_total += 1
                        processed_count += 1
                        update_mission_job(
                            mission_id,
                            processed=processed_count,
                            rejected_count=rejected_total,
                            estimated_cost_usd=cost_tracker.total_cost_usd,
                        )
                    return

                seq, compliance_ok, compliance_notes = await writer_agent.run(
                    client_dna=client_dna,
                    research=research,
                    contact_name=lead.get("contact_name", ""),
                    booking_link=booking_link,
                    cost_tracker=cost_tracker,
                )

                insert_prospect(
                    mission_id,
                    {
                        **research.model_dump(),
                        **seq.model_dump(),
                        "compliance_passed": compliance_ok,
                        "compliance_notes": compliance_notes,
                        "contact_name": lead.get("contact_name", ""),
                        "verified_email": lead.get("verified_email", ""),
                        "email_verification_status": lead.get("email_verification_status", ""),
                        "status": "DRAFT",
                    },
                )
                async with progress_lock:
                    processed_count += 1
                    update_mission_job(
                        mission_id,
                        processed=processed_count,
                        rejected_count=rejected_total,
                        estimated_cost_usd=cost_tracker.total_cost_usd,
                    )

        await asyncio.gather(*[_process_survivor(lead) for lead in survivors])

        update_mission_dna_and_status(mission_id, status="completed")
        update_mission_job(
            mission_id,
            status="completed",
            stage="completed",
            processed=processed_count,
            total=len(survivors),
            rejected_count=rejected_total,
            estimated_cost_usd=cost_tracker.total_cost_usd,
        )

    except asyncio.CancelledError:
        cancel_mission_job(mission_id, cost_usd=cost_tracker.total_cost_usd)
    except MissionBudgetExceeded as budget_exc:
        update_mission_dna_and_status(mission_id, status="halted_budget")
        update_mission_job(
            mission_id,
            status="halted_budget",
            stage="halted_budget",
            estimated_cost_usd=cost_tracker.total_cost_usd,
            error_message=str(budget_exc),
        )
    except Exception as exc:
        update_mission_dna_and_status(mission_id, status="failed")
        update_mission_job(
            mission_id,
            status="failed",
            stage="failed",
            estimated_cost_usd=cost_tracker.total_cost_usd,
            error_message=str(exc),
        )
    finally:
        ACTIVE_MISSION_TASKS.pop(mission_id, None)
