"""Unit and endpoint tests for client-ready CSV and Word (.docx) mission exports."""

from __future__ import annotations

import csv
import io

from docx import Document
from fastapi.testclient import TestClient

from backend.export_service import build_client_csv, build_client_docx, mission_filename_slug
from backend.main import app


def _sample_mission() -> dict:
    return {
        "id": 999,
        "client_url": "https://analyticsdepot.com/",
        "client_name": "Analytics Depot",
        "icp_description": "SMB and mid-market analytics and consulting firms",
        "created_at": "2026-12-04T16:30:00+00:00",
        "client_dna": {
            "product_summary": "AI-powered analytics for natural-language data queries.",
            "core_value_prop": "Instant charts and answers without SQL.",
            "target_buyer_titles": ["CEO", "Sales Director"],
            "proof_points": [],
        },
        "prospects": [
            {
                "id": 1,
                "mission_id": 999,
                "company_name": "Working Planet Marketing Group",
                "domain": "workingplanet.com",
                "icp_fit_score": 9,
                "profile_fit": 2,
                "stack_or_need_fit": 3,
                "buying_signal": 2,
                "reachability": 2,
                "is_competitor": False,
                "disqualified_reason": "",
                "why_this_lead": "Uses GA4, Google Sheets, Stripe for profit attribution.",
                "fit_reasoning": "Strong fit for automated BI without SQL.",
                "verified_buying_trigger": "Profit-driven marketing solutions expansion.",
                "trigger_source_url": "https://workingplanet.com/",
                "unverified_trigger": False,
                "likely_pain_point": "Manual aggregation across GA4 and Stripe.",
                "recommended_angle": "Automate cross-source attribution dashboards.",
                "target_persona_title": "Chief Executive Officer",
                "contact_name": "Emma Davis",
                "verified_email": "emma@workingplanet.com",
                "email_verification_status": "csv_verified",
                "email_1_subject": "GA4 + Stripe reporting for Working Planet",
                "email_1_body": "Hi Emma, noticed your team combines GA4, Sheets, and Stripe.",
                "email_2_followup": "Checking back on automating profit reporting.",
                "email_3_breakup": "Closing the loop here.",
                "linkedin_connection_note": "Hi Emma, would love to connect.",
                "linkedin_dm_followup": "Happy to share a quick demo.",
                "approved": False,
                "status": "DRAFT",
            },
            {
                "id": 2,
                "mission_id": 999,
                "company_name": "Rival BI",
                "domain": "rivalbi.com",
                "icp_fit_score": 0,
                "profile_fit": 0,
                "stack_or_need_fit": 0,
                "buying_signal": 0,
                "reachability": 0,
                "is_competitor": True,
                "disqualified_reason": "Direct analytics platform competitor.",
                "why_this_lead": "",
                "fit_reasoning": "",
                "verified_buying_trigger": "",
                "trigger_source_url": "",
                "unverified_trigger": False,
                "likely_pain_point": "",
                "recommended_angle": "",
                "target_persona_title": "CEO",
                "contact_name": "",
                "verified_email": "",
                "email_verification_status": "",
                "email_1_subject": "",
                "email_1_body": "",
                "email_2_followup": "",
                "email_3_breakup": "",
                "linkedin_connection_note": "",
                "linkedin_dm_followup": "",
                "approved": False,
                "status": "DRAFT",
            },
        ],
    }


def test_build_client_csv_excludes_internal_and_rejected_by_default() -> None:
    mission = _sample_mission()
    csv_text = build_client_csv(mission["prospects"])
    rows = list(csv.DictReader(io.StringIO(csv_text)))

    assert len(rows) == 1
    row = rows[0]
    assert row["Company Name"] == "Working Planet Marketing Group"
    assert row["Work Email"] == "emma@workingplanet.com"
    assert row["Evidence (Why This Lead)"] == "Uses GA4, Google Sheets, Stripe for profit attribution."
    assert row["Verified Buying Trigger"] == "Profit-driven marketing solutions expansion."
    assert row["Likely Pain Point"] == "Manual aggregation across GA4 and Stripe."
    assert row["Email 1 Subject"] == "GA4 + Stripe reporting for Working Planet"
    assert "mission_id" not in row
    assert "approved" not in row


def test_build_client_docx_contains_dossiers_sequences_and_appendix() -> None:
    mission = _sample_mission()
    docx_bytes = build_client_docx(mission)
    doc = Document(io.BytesIO(docx_bytes))

    full_text = "\n".join(p.text for p in doc.paragraphs)
    table_text = "\n".join(
        cell.text for t in doc.tables for row in t.rows for cell in row.cells
    )
    combined = f"{full_text}\n{table_text}"

    assert mission_filename_slug(mission) == "analyticsdepot_com"
    assert "Working Planet Marketing Group" in combined
    assert "emma@workingplanet.com" in combined
    assert "Uses GA4, Google Sheets, Stripe for profit attribution." in combined
    assert "Profit-driven marketing solutions expansion." in combined
    assert "Manual aggregation across GA4 and Stripe." in combined
    assert "GA4 + Stripe reporting for Working Planet" in combined
    assert "Rival BI" in combined
    assert "Direct analytics platform competitor." in combined


def test_export_endpoints_against_latest_mission_if_present() -> None:
    client = TestClient(app)
    missions_resp = client.get("/api/missions")
    assert missions_resp.status_code == 200
    missions = missions_resp.json()["missions"]
    if not missions:
        return

    latest_id = missions[0]["id"]
    csv_resp = client.get(f"/api/missions/{latest_id}/export-csv?scope=client")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "Evidence (Why This Lead)" in csv_resp.text

    doc_resp = client.get(f"/api/missions/{latest_id}/export-doc")
    assert doc_resp.status_code == 200
    assert "wordprocessingml.document" in doc_resp.headers["content-type"]
    doc = Document(io.BytesIO(doc_resp.content))
    assert len(doc.paragraphs) > 5
