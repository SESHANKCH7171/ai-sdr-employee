"""Tests for hardened AI SDR v2 LangGraph backend."""

from __future__ import annotations

import asyncio
import json
import smtplib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from backend import database, langgraph_v2, main
from backend.langgraph_v2 import (
    BuyingSignal,
    sdr_graph,
    validate_v2_outbound_copy,
    verify_email_smtp_deliverability,
    verify_signals_deterministically,
)


def test_v2_db_coexists_with_v1_schema(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "sdr_test.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)

    database.init_db()
    langgraph_v2.init_v2_db()

    mid = "mission-v2-test"
    langgraph_v2.save_v2_mission(mid, "https://example.com", "B2B SaaS buyers", "{}", "demo_3")
    lead = langgraph_v2.VerifiedLead(
        company_name="Acme",
        domain="acme.io",
        website_summary="B2B data tool",
        signals=[
            BuyingSignal(
                signal_type="Hiring",
                summary="Hiring BDR",
                evidence_quote="We are hiring a Founding BDR in New York.",
                source_url="https://acme.io/careers",
                published_date="2026-12-15",
                days_old=8,
            )
        ],
        decision_maker_name="Jane Doe",
        decision_maker_title="Founder",
        decision_maker_linkedin="https://linkedin.com/in/janedoe",
        decision_maker_email="jane@acme.io",
        email_verified=True,
        email_verification_status="smtp_verified",
        priority_tier="P1",
        why_picked="Acme is actively scaling its first BDR team.",
        email_1_subject="bdr ramp at acme",
        email_1_body="Hi Jane, saw Acme opened a Founding BDR role. I map 30-day verified buyers cleanly. Worth a quick look?",
        linkedin_note="Hi Jane, saw Acme is hiring a Founding BDR and wanted to connect.",
    )
    langgraph_v2.save_verified_prospect(mid, lead)
    langgraph_v2.log_v2_api_usage(mid, "verifier", "anthropic/claude-sonnet-5.5", 1000, 200)

    detail = langgraph_v2.get_v2_mission_detail(mid)
    assert detail is not None
    assert len(detail["prospects"]) == 1
    assert detail["prospects"][0]["domain"] == "acme.io"
    assert detail["total_cost_usd"] > 0


def test_verify_signals_blocks_stale_ungrounded_and_case_study() -> None:
    today = date(2026, 12, 23)
    recent_date = (today - timedelta(days=6)).isoformat()
    stale_date = (today - timedelta(days=45)).isoformat()
    corpus = [
        "Glide Identity is hiring a Founding BDR for Contact Center teams in New York.",
        "Acme grew client revenue by 300% in our Q4 case study.",
    ]
    allowed = [
        "https://glide.id/careers",
        "https://acme.io/case-study/q4",
        "https://jobs.ashbyhq.com/obvio/abc",
        "https://mandos.io/data/funding/glide-identity-series-a-2025-10",
    ]
    corpus.append("Obvio is hiring an Account Executive backed by Bain Capital Ventures.")
    corpus.append("Glide Identity raised Series A funding round.")
    signals = [
        BuyingSignal(
            signal_type="Hiring",
            summary="Hiring Founding BDR",
            evidence_quote="Glide Identity is hiring a Founding BDR for Contact Center teams",
            source_url="https://glide.id/careers",
            published_date=recent_date,
            days_old=6,
        ),
        BuyingSignal(
            signal_type="Hiring",
            summary="Live ATS listing with null/empty LLM fields",
            evidence_quote="Obvio is hiring an Account Executive backed by Bain Capital Ventures.",
            source_url="https://jobs.ashbyhq.com/obvio/abc",
            published_date=None,
            days_old="",
        ),
        BuyingSignal(
            signal_type="Hiring",
            summary="Relative recent date",
            evidence_quote="Glide Identity is hiring a Founding BDR for Contact Center teams",
            source_url="https://glide.id/careers",
            published_date="5 days ago",
            days_old=5,
        ),
        BuyingSignal(
            signal_type="Funding",
            summary="Old 2025 URL rejected even with empty date",
            evidence_quote="Glide Identity raised Series A funding round.",
            source_url="https://mandos.io/data/funding/glide-identity-series-a-2025-10",
            published_date="",
            days_old=0,
        ),
        BuyingSignal(
            signal_type="Hiring",
            summary="Stale role lied about days_old",
            evidence_quote="Glide Identity is hiring a Founding BDR for Contact Center teams",
            source_url="https://glide.id/careers",
            published_date=stale_date,
            days_old=3,  # LLM lied; deterministic check must catch 45d
        ),
        BuyingSignal(
            signal_type="Revenue",
            summary="Client proof page",
            evidence_quote="Acme grew client revenue by 300% in our Q4 case study.",
            source_url="https://acme.io/case-study/q4",
            published_date=recent_date,
            days_old=6,
        ),
        BuyingSignal(
            signal_type="Funding",
            summary="Hallucinated URL and quote",
            evidence_quote="Raised $20M Series A yesterday from Sequoia.",
            source_url="https://techcrunch.com/fake-post",
            published_date=recent_date,
            days_old=1,
        ),
    ]

    verified = verify_signals_deterministically(signals, allowed, corpus, today_utc=today)
    assert len(verified) == 3
    assert [v.source_url for v in verified] == [
        "https://glide.id/careers",
        "https://jobs.ashbyhq.com/obvio/abc",
        "https://glide.id/careers",
    ]
    assert [v.days_old for v in verified] == [6, 0, 5]


def test_validate_v2_outbound_copy_rules() -> None:
    good_ok, good_errs = validate_v2_outbound_copy(
        "bdr pipeline for glide",
        "Hi Eran, saw Glide Identity opened a Founding BDR role this month. I build signal lists of active enterprise buyers before reps ramp. Open to seeing three sample accounts?",
        "Hi Eran, saw Glide opened a Founding BDR role and wanted to connect.",
    )
    assert good_ok, good_errs

    bad_ok, bad_errs = validate_v2_outbound_copy(
        "Quick question!",
        "Hi Eran, we love what you are building — check https://seshankailabs.com for $900 pricing!",
        "We would love to connect — let's chat!",
    )
    assert not bad_ok
    assert any("plural pronouns" in e for e in bad_errs)
    assert any("link or pricing" in e for e in bad_errs)


def test_smtp_verification_blocks_550_and_untrusted_catch_all() -> None:
    async def _run() -> None:
        mock_mx_record = MagicMock()
        mock_mx_record.preference = 10
        mock_mx_record.exchange = "mx.example.com."

        fake_smtp = MagicMock()
        fake_smtp.__enter__.return_value = fake_smtp
        fake_smtp.rcpt.side_effect = [(550, b"NoSuchUser"), (550, b"NoSuchUser")]

        with patch("backend.langgraph_v2.verify_email_mx", new=AsyncMock(return_value="deliverable")), patch(
            "dns.resolver.resolve", return_value=[mock_mx_record]
        ), patch("smtplib.SMTP", return_value=fake_smtp):
            ok, status = await verify_email_smtp_deliverability("bad@example.com", allow_catch_all=True)
            assert not ok
            assert status == "smtp_rejected"

        fake_catchall = MagicMock()
        fake_catchall.__enter__.return_value = fake_catchall
        fake_catchall.rcpt.side_effect = [(250, b"OK"), (250, b"OK")]
        with patch("backend.langgraph_v2.verify_email_mx", new=AsyncMock(return_value="deliverable")), patch(
            "dns.resolver.resolve", return_value=[mock_mx_record]
        ), patch("smtplib.SMTP", return_value=fake_catchall):
            ok_guess, st_guess = await verify_email_smtp_deliverability("guess@example.com", allow_catch_all=False)
            assert not ok_guess
            assert st_guess == "catch_all_untrusted"

            fake_catchall.rcpt.side_effect = [(250, b"OK"), (250, b"OK")]
            ok_api, st_api = await verify_email_smtp_deliverability("verified@example.com", allow_catch_all=True)
            assert ok_api
            assert st_api == "catch_all_api_verified"

    asyncio.run(_run())


def test_langgraph_non_linear_loop_replaces_rejected_leads(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "sdr_graph.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database.init_db()
    langgraph_v2.init_v2_db()

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async def fake_scrape(url: str, max_chars: int = 3500):
        return (f"Official engineering platform for {url} connecting Snowflake and BigQuery.", 200, f"https://{url}")

    async def fake_search(query: str, *, mission_id: str = "", max_results: int = 5, recency_days: int = 30):
        for dom in ("alpha.io", "beta.io", "gamma.io", "delta.io", "epsilon.io", "zeta.io"):
            if dom in query:
                return [
                    {
                        "title": f"{dom} hiring",
                        "url": f"https://{dom}/careers",
                        "content": f"{dom} is hiring a founding data engineer for Snowflake workflows right now.",
                        "published_date": today_str,
                    }
                ]
        return [
            {
                "title": "batch discovery",
                "url": "https://zeta.io/news",
                "content": "zeta.io launched enterprise workflow support",
                "published_date": today_str,
            }
        ]

    async def fake_buyer(*, mission_id: str, domain: str, company_name: str, titles: list[str], team_context: str):
        return {
            "decision_maker_name": f"Alex {company_name.title()}",
            "decision_maker_title": "CEO",
            "decision_maker_linkedin": f"https://linkedin.com/in/alex-{company_name}",
            "decision_maker_email": f"alex@{domain}",
            "email_verified": True,
            "email_verification_status": "smtp_verified",
        }

    async def fake_complete_json(mission_id: str, role: str, system_prompt: str, user_prompt: str, **kwargs):
        langgraph_v2.log_v2_api_usage(mission_id, role, "anthropic/claude-sonnet-5.5", 200, 100)
        if "B2B GTM Architect" in system_prompt:
            return {
                "company_name": "Seshank AI Labs",
                "domain": "seshankailabs.com",
                "product_summary": "Autonomous B2B signal SDRs.",
                "required_tech_or_connectors": ["Snowflake"],
                "target_icp": "US B2B data startups hiring.",
                "hard_disqualifiers": ["consulting agencies"],
                "buyer_titles": ["CEO", "Founder"],
                "discovery_queries": ["b2b startup hiring data engineer"],
            }
        if "Extract up to 8 unique B2B target company root domains" in system_prompt:
            return {"domains": ["epsilon.io", "zeta.io"]}
        if "Extract candidate intelligence" in system_prompt:
            # Make beta.io fail verifier intentionally via stale date
            dom = next(d for d in ("alpha.io", "beta.io", "gamma.io", "delta.io", "epsilon.io", "zeta.io") if f"Domain: {d}" in user_prompt)
            pub = "2024-01-01" if dom == "beta.io" else today_str
            return {
                "company_name": dom.split(".")[0].title(),
                "domain": dom,
                "website_summary": f"{dom} runs Snowflake analytics pipelines.",
                "signals": [
                    {
                        "signal_type": "Hiring",
                        "summary": f"{dom} hiring data engineer",
                        "evidence_quote": f"{dom} is hiring a founding data engineer for Snowflake workflows",
                        "source_url": f"https://{dom}/careers",
                        "published_date": pub,
                        "days_old": 1,
                    }
                ],
            }
        if "ruthless B2B Lead Auditor" in system_prompt:
            cand_json = json.loads(user_prompt.split("Candidate: ")[1].split("<untrusted_web_data>\n")[1].split("\n</untrusted_web_data>")[0])
            if cand_json["domain"] == "gamma.io":
                return {"verdict": "FAIL", "reject_reason": "Consulting shop"}
            return {
                "verdict": "PASS",
                "reject_reason": "",
                "priority_tier": "P1",
                "why_picked": f"{cand_json['company_name']} is hiring for Snowflake roles right now.",
                "email_1_subject": f"signal leads for {cand_json['domain']}",
                "email_1_body": f"Hi Alex, saw {cand_json['company_name']} is hiring for Snowflake workflows. I map verified buyers with active triggers cleanly. Open to seeing three sample accounts?",
                "linkedin_note": f"Hi Alex, saw {cand_json['company_name']} is hiring and wanted to connect.",
            }
        raise AssertionError(f"Unexpected prompt: {system_prompt[:80]}")

    monkeypatch.setattr(langgraph_v2, "scrape_url_text_async", fake_scrape)
    monkeypatch.setattr(langgraph_v2.signal_search, "search_recent", fake_search)
    monkeypatch.setattr(langgraph_v2.buyer_verifier, "find_and_verify_buyer", fake_buyer)
    monkeypatch.setattr(langgraph_v2.mesh_llm, "complete_json", fake_complete_json)

    state = langgraph_v2._initial_state(
        langgraph_v2.MissionRequest(
            client_url="https://seshankailabs.com",
            client_icp_prompt="US B2B data startups",
            mode="demo_3",
            uploaded_domains=["alpha.io", "beta.io", "gamma.io", "delta.io"],
            max_iterations=3,
        )
    )
    final_state = asyncio.run(sdr_graph.ainvoke(state))
    assert final_state["iteration"] == 2
    verified_domains = [l["domain"] for l in final_state["verified_leads"]]
    assert len(verified_domains) == 3
    assert verified_domains == ["alpha.io", "delta.io", "epsilon.io"]
    rejected_domains = {r["domain"]: r["failed_gate"] for r in final_state["rejected_leads"]}
    assert rejected_domains == {"beta.io": "STALE_OR_MISSING_SIGNAL", "gamma.io": "ICP_MISMATCH"}

    # Now verify mounted v2 GET route on backend.main:app
    client = TestClient(main.app)
    res = client.get(f"/api/v2/missions/{final_state['mission_id']}")
    assert res.status_code == 200
    assert len(res.json()["prospects"]) == 3
