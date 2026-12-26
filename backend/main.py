"""FastAPI application for the 4-stage Autonomous B2B SDR backend."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .agents import (
    ClientDNAAgent,
    ReplyTriageAgent,
    call_mesh_json_async,
    scrape_url_text_async,
)
from .config import get_settings
from .database import (
    create_mission,
    get_mission_detail,
    get_mission_job,
    get_mission_prospects,
    get_prospect,
    get_sent_and_dnc_ledger,
    init_db,
    list_missions,
    mark_prospect_sent,
    save_triage_result,
    set_prospect_approval,
    set_prospect_dnc,
    update_prospect_enriched_email,
)
from .email_service import fetch_unread_replies, send_hostinger_email
from .export_service import (
    build_client_csv,
    build_client_docx,
    mission_filename_slug,
)
from .funnel import (
    ACTIVE_MISSION_TASKS,
    ENRICHED_CSV_PATH,
    cancel_active_mission,
    execute_4stage_mission,
    parse_uploaded_csv,
)
from .guardrails import UNTRUSTED_DATA_SYSTEM_RULE, wrap_untrusted
from .langgraph_v2 import init_v2_db, v2_router
from .quota import (
    SearchWaterfallClient,
    apollo_match_email,
    apollo_search_decision_maker,
    get_quota_summary,
    getprospect_find_email,
)
from .schemas import (
    ApproveProspectRequest,
    ExtractIcpRequest,
    RunMissionRequest,
    SendEmailRequest,
    TriageReplyRequest,
)


class _ExtractedContact(BaseModel):
    full_name: str = ""
    title: str = ""


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    init_v2_db()
    yield


app = FastAPI(title="AI SDR Employee API", version="2.0.0", lifespan=lifespan)
app.include_router(v2_router)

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


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    s = get_settings()
    return {
        "status": "ok",
        "mesh_configured": bool(s.mesh_api_key),
        "triage_model": s.mesh_triage_model,
        "writer_model": s.mesh_writer_model,
        "fallback_model": s.mesh_fallback_model,
        "max_mission_cost_usd": s.max_mission_cost_usd,
    }


@app.get("/api/quotas")
def get_quotas() -> dict[str, Any]:
    return get_quota_summary()


@app.get("/api/preset-targets")
def get_preset_targets() -> dict[str, Any]:
    """Return top 15 hiring B2B companies from output/us_b2b_sdr_jds_enriched.csv."""
    if not ENRICHED_CSV_PATH.exists():
        return {"targets": []}

    seen: set[str] = set()
    targets: list[dict[str, str]] = []
    with ENRICHED_CSV_PATH.open("r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            company = (row.get("company_name") or "").strip()
            if not company or company.lower() in seen:
                continue
            seen.add(company.lower())
            targets.append(
                {
                    "company_name": company,
                    "job_title": (row.get("job_title") or "").strip(),
                    "location": (row.get("location") or "").strip(),
                    "industries": (row.get("industries") or "").strip(),
                    "salary_range": (row.get("salary_range") or "").strip(),
                    "posted_time": (row.get("posted_time") or "").strip(),
                    "job_url": (row.get("job_url") or "").strip(),
                }
            )
            if len(targets) >= 15:
                break

    return {"targets": targets}


@app.post("/api/upload-csv")
async def upload_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    """Parse PhantomBuster Jobs CSV, Sales Nav People CSV, or MidEast Funded CSV."""
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded CSV file is empty")
    schema_name, leads = parse_uploaded_csv(raw_bytes)
    if not leads:
        raise HTTPException(status_code=400, detail="Could not detect any valid company rows in CSV")
    return {
        "schema_detected": schema_name,
        "total_rows": len(leads),
        "leads": leads,
    }


@app.post("/api/extract-icp")
async def extract_icp(payload: ExtractIcpRequest) -> dict[str, Any]:
    """Scrape client_url (or read brand_memory.json) and return ClientDNA + suggested ICP description."""
    try:
        dna = await ClientDNAAgent().run(payload.client_url, payload.client_name)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"ClientDNAAgent failed: {exc}") from exc

    titles = ", ".join(dna.target_buyer_titles[:5])
    icp_description = (
        f"B2B companies targeting {titles}. Ideal fit: {dna.core_value_prop}"
        if titles
        else dna.core_value_prop
    )
    return {
        "client_url": payload.client_url,
        "client_dna": dna.model_dump(),
        "icp_description": icp_description,
    }


@app.post("/api/run-mission")
async def run_mission(payload: RunMissionRequest) -> dict[str, Any]:
    """Create mission job and execute the 4-stage async funnel in a cancellable asyncio task."""
    if not payload.target_companies and not payload.staged_leads:
        raise HTTPException(
            status_code=400,
            detail="Provide target_companies or upload a CSV first.",
        )

    client_name = payload.client_name or payload.client_url
    mission_id = create_mission(
        client_url=payload.client_url,
        client_name=client_name,
        icp_description=payload.icp_description,
        client_dna={},
        status="running",
    )

    task = asyncio.create_task(
        execute_4stage_mission(
            mission_id=mission_id,
            client_url=payload.client_url,
            client_name=client_name,
            icp_description=payload.icp_description,
            raw_targets=payload.target_companies,
            staged_leads=payload.staged_leads,
            excluded_companies=payload.excluded_companies,
            max_deep_research=payload.max_deep_research,
            booking_link=payload.booking_link,
            use_jev_prefilter=payload.use_jev_prefilter,
        )
    )
    ACTIVE_MISSION_TASKS[mission_id] = task

    return {
        "mission_id": mission_id,
        "status": "running",
    }


@app.post("/api/missions/{mission_id}/cancel")
def cancel_mission(mission_id: int) -> dict[str, Any]:
    """Stop an active mission and persist partial saved prospects."""
    job = cancel_active_mission(mission_id)
    if not job:
        raise HTTPException(status_code=404, detail="Mission job not found")
    return {**job, "quotas": get_quota_summary()}


@app.get("/api/missions")
def get_all_missions() -> dict[str, Any]:
    return {"missions": list_missions()}


@app.get("/api/missions/{mission_id}")
def get_mission(mission_id: int) -> dict[str, Any]:
    mission = get_mission_detail(mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail="Mission not found")
    return mission


@app.get("/api/missions/{mission_id}/status")
def get_mission_status(mission_id: int) -> dict[str, Any]:
    job = get_mission_job(mission_id)
    if not job:
        raise HTTPException(status_code=404, detail="Mission job not found")
    return {**job, "quotas": get_quota_summary()}


@app.patch("/api/prospects/{prospect_id}/approve")
def approve_prospect(prospect_id: int, payload: ApproveProspectRequest) -> dict[str, Any]:
    updated = set_prospect_approval(prospect_id, payload.approved)
    if not updated:
        raise HTTPException(status_code=404, detail="Prospect not found")
    return updated


@app.patch("/api/prospects/{prospect_id}/dnc")
def dnc_prospect(prospect_id: int) -> dict[str, Any]:
    updated = set_prospect_dnc(prospect_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Prospect not found")
    return updated


@app.post("/api/prospects/{prospect_id}/enrich-email")
async def enrich_prospect_email(prospect_id: int) -> dict[str, Any]:
    """Find decision maker (free fallback if Apollo search restricted) + Apollo /people/match + MX check."""
    prospect = get_prospect(prospect_id)
    if not prospect:
        raise HTTPException(status_code=404, detail="Prospect not found")

    domain = (prospect.get("domain") or "").strip()
    company_name = (prospect.get("company_name") or "").strip()
    contact_name = (prospect.get("contact_name") or "").strip()
    linkedin_url = ""

    # Step 1: Resolve full name if missing
    if len(contact_name.split()) < 2:
        person = await apollo_search_decision_maker(
            domain=domain,
            titles=[prospect.get("target_persona_title") or "Founder", "CEO", "VP Sales", "Co-Founder"],
        )
        if person:
            contact_name = person["full_name"]
            linkedin_url = person.get("linkedin_url", "")
        else:
            # Free /about /team scrape + 1 SearchWaterfall fallback
            snippets: list[str] = []
            if domain:
                for path in ("/about", "/team", "/leadership", ""):
                    txt, code, _ = await scrape_url_text_async(f"https://{domain}{path}", max_chars=2000)
                    if code == 200 and txt:
                        snippets.append(txt)
                    if len("\n".join(snippets)) > 2500:
                        break
            if snippets:
                extracted = await call_mesh_json_async(
                    messages=[
                        {
                            "role": "system",
                            "content": f"Extract the top decision maker's full name and title. {UNTRUSTED_DATA_SYSTEM_RULE} Return JSON only.",
                        },
                        {
                            "role": "user",
                            "content": (
                                f"Find the Founder, CEO, or VP Sales name for {company_name} ({domain}). "
                                'Return {"full_name": "...", "title": "..."} or empty strings if not found.\n'
                                + wrap_untrusted("\n".join(snippets), max_chars=3500)
                            ),
                        },
                    ],
                    schema_cls=_ExtractedContact,
                    provider_label="mesh_triage",
                )
                if extracted.full_name:
                    contact_name = extracted.full_name

            # If homepage/about didn't list a person, query Tavily -> Serper -> SerpAPI for LinkedIn decision maker
            if not contact_name:
                hits, _ = await SearchWaterfallClient().search(
                    f'"{company_name}" (Founder OR CEO OR "VP Sales") site:linkedin.com/in',
                    max_results=3,
                )
                if hits:
                    extracted = await call_mesh_json_async(
                        messages=[
                            {
                                "role": "system",
                                "content": f"Extract the top decision maker's full name and title. {UNTRUSTED_DATA_SYSTEM_RULE} Return JSON only.",
                            },
                            {
                                "role": "user",
                                "content": (
                                    f"Find the Founder, CEO, or VP Sales name for {company_name} ({domain}). "
                                    'Return {"full_name": "...", "title": "..."} or empty strings if not found.\n'
                                    + wrap_untrusted(json.dumps(hits), max_chars=3500)
                                ),
                            },
                        ],
                        schema_cls=_ExtractedContact,
                        provider_label="mesh_triage",
                    )
                    if extracted.full_name:
                        contact_name = extracted.full_name

    if not contact_name:
        return {
            "prospect": prospect,
            "verified_email": "",
            "email_verification_status": "name_not_found",
            "error": "Could not identify a decision maker name for Apollo match.",
            "quotas": get_quota_summary(),
        }

    # Step 2: Apollo /v1/people/match (10/day cap) -> fallback to GetProspect (/v2/email/find)
    provider_used = "apollo"
    match_res = await apollo_match_email(
        full_name=contact_name,
        domain=domain,
        company_name=company_name,
        linkedin_url=linkedin_url,
    )
    if not match_res.get("email"):
        gp_res = await getprospect_find_email(
            full_name=contact_name,
            domain=domain,
            company_name=company_name,
        )
        if gp_res.get("email"):
            match_res = gp_res
            provider_used = "getprospect"

    verified_email = match_res.get("email", "")
    verification_status = match_res.get("status", "")
    resolved_name = match_res.get("contact_name") or contact_name

    updated = update_prospect_enriched_email(
        prospect_id=prospect_id,
        contact_name=resolved_name,
        verified_email=verified_email,
        email_verification_status=verification_status,
    )
    return {
        "prospect": updated or prospect,
        "verified_email": verified_email,
        "email_verification_status": verification_status,
        "provider_used": provider_used if verified_email else "",
        "error": match_res.get("error", ""),
        "quotas": get_quota_summary(),
    }


@app.get("/api/missions/{mission_id}/export-csv")
def export_mission_csv(
    mission_id: int,
    scope: str = "all",
    include_rejected: bool = False,
) -> StreamingResponse:
    if scope not in ("all", "approved", "client"):
        raise HTTPException(status_code=400, detail="scope must be 'all', 'approved', or 'client'")

    if scope == "client":
        mission = get_mission_detail(mission_id)
        if not mission:
            raise HTTPException(status_code=404, detail="Mission not found")
        csv_text = build_client_csv(mission.get("prospects", []), include_rejected=include_rejected)
        slug = mission_filename_slug(mission)
        headers = {
            "Content-Disposition": f"attachment; filename={slug}_client_leads.csv"
        }
        return StreamingResponse(iter([csv_text]), media_type="text/csv", headers=headers)

    prospects = get_mission_prospects(mission_id, scope=scope)
    if prospects is None:
        raise HTTPException(status_code=404, detail="Mission not found")

    output = io.StringIO()
    if prospects:
        fieldnames = list(prospects[0].keys())
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(prospects)
    else:
        output.write("id,mission_id,company_name\n")

    output.seek(0)
    headers = {
        "Content-Disposition": f"attachment; filename=mission_{mission_id}_{scope}_prospects.csv"
    }
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers=headers)


@app.get("/api/missions/{mission_id}/export-doc")
def export_mission_doc(mission_id: int, include_rejected: bool = True) -> StreamingResponse:
    """Download a formatted Word (.docx) Lead Intelligence & Outbound Playbook for clients."""
    mission = get_mission_detail(mission_id)
    if not mission:
        raise HTTPException(status_code=404, detail="Mission not found")

    docx_bytes = build_client_docx(mission, include_rejected=include_rejected)
    slug = mission_filename_slug(mission)
    headers = {
        "Content-Disposition": f"attachment; filename={slug}_lead_intelligence_playbook.docx"
    }
    return StreamingResponse(
        iter([docx_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers=headers,
    )


@app.get("/api/ledger")
def get_ledger() -> dict[str, Any]:
    """Return all SENT and DNC companies from sdr.db."""
    items = get_sent_and_dnc_ledger()
    return {"count": len(items), "items": items}


@app.get("/api/ledger/export-csv")
def export_ledger_csv() -> StreamingResponse:
    items = get_sent_and_dnc_ledger()
    output = io.StringIO()
    if items:
        writer = csv.DictWriter(output, fieldnames=list(items[0].keys()))
        writer.writeheader()
        writer.writerows(items)
    else:
        output.write("id,mission_id,company_name,domain,contact_name,verified_email,sent_to_email,status,sent_at\n")
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sent_and_dnc_ledger.csv"},
    )


@app.post("/api/triage-reply")
async def triage_reply(payload: TriageReplyRequest) -> dict[str, Any]:
    agent = ReplyTriageAgent()
    try:
        result = await agent.run(
            reply_text=payload.reply_text,
            prospect_name=payload.prospect_name,
            company_name=payload.company_name,
            booking_link=payload.booking_link,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"ReplyTriageAgent failed: {exc}") from exc

    triage_dict = result.model_dump()
    triage_id = save_triage_result(
        prospect_name=payload.prospect_name,
        company_name=payload.company_name,
        reply_text=payload.reply_text,
        triage=triage_dict,
    )
    return {"id": triage_id, **triage_dict}


@app.post("/api/send-email")
def send_email_endpoint(payload: SendEmailRequest) -> dict[str, Any]:
    """Send an email via Hostinger SMTP and mark the prospect SENT if prospect_id is given."""
    try:
        result = send_hostinger_email(
            to_email=payload.to_email,
            subject=payload.subject,
            body=payload.body,
            reply_to_message_id=payload.reply_to_message_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"SMTP send failed: {exc}") from exc

    updated_prospect = None
    if payload.prospect_id is not None:
        updated_prospect = mark_prospect_sent(
            prospect_id=payload.prospect_id,
            to_email=payload.to_email,
            sent_at=result["sent_at"],
        )

    return {
        **result,
        "prospect_id": payload.prospect_id,
        "prospect_status": updated_prospect["status"] if updated_prospect else None,
    }


@app.get("/api/inbox/sync")
async def sync_inbox(
    limit: int = 15,
    booking_link: str = "https://cal.com/seshank-ai-labs/15min",
) -> dict[str, Any]:
    """Fetch unread Hostinger IMAP emails and run ReplyTriageAgent on each."""
    try:
        unread = fetch_unread_replies(limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"IMAP sync failed: {exc}") from exc

    agent = ReplyTriageAgent()
    synced_messages: list[dict[str, Any]] = []
    for msg in unread:
        triage_data: dict[str, Any] | None = None
        triage_error: str | None = None
        try:
            triaged = await agent.run(
                reply_text=msg["body"] or msg["subject"],
                prospect_name=msg["from_name"],
                company_name=msg["from_email"].split("@")[-1] if "@" in msg["from_email"] else None,
                booking_link=booking_link,
            )
            triage_data = triaged.model_dump()
            save_triage_result(
                prospect_name=msg["from_name"],
                company_name=msg["from_email"],
                reply_text=msg["body"] or msg["subject"],
                triage=triage_data,
            )
        except Exception as exc:
            triage_error = str(exc)

        synced_messages.append(
            {
                **msg,
                "triage": triage_data,
                "triage_error": triage_error,
            }
        )

    return {"count": len(synced_messages), "messages": synced_messages}
