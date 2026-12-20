"""Unit tests for the 3 targeted anti-hallucination fixes."""

from __future__ import annotations

import asyncio

from backend.agents import normalize_target_domain
from backend.funnel import apply_stage1b_grounding_gate, run_stage1a_business_model_gate
from backend.guardrails import (
    _normalize_url_parts,
    is_client_claim_misattribution,
    is_client_proof_url,
    validate_grounded_url,
    verify_verbatim_evidence,
)
from backend.quota import _is_blocked_domain
from backend.schemas import (
    ClientDNA,
    Stage1AClassificationBatchResponse,
    Stage1AClassificationItem,
    Stage1ScoreItem,
)


def test_fix1_domain_cleaning_preserves_leading_w() -> None:
    assert normalize_target_domain("https://www.whitelabeledmedia.com/about") == (
        "whitelabeledmedia.com",
        "whitelabeledmedia.com",
    )
    assert normalize_target_domain("whitelabeledmedia.com") == (
        "whitelabeledmedia.com",
        "whitelabeledmedia.com",
    )
    assert normalize_target_domain("https://www.workingplanet.com:443/") == (
        "workingplanet.com",
        "workingplanet.com",
    )
    assert _normalize_url_parts("https://www.whitelabeledmedia.com/pricing/") == (
        "whitelabeledmedia.com",
        "/pricing",
    )
    assert _is_blocked_domain("https://www.whitelabeledmedia.com") is False
    assert _is_blocked_domain("https://www.youtube.com/watch?v=123") is True
    assert validate_grounded_url(
        "https://www.whitelabeledmedia.com/",
        ["https://whitelabeledmedia.com"],
    ) == ("https://whitelabeledmedia.com", False)


def test_fix2_stage1a_business_model_gate_rejects_competitors_before_scoring() -> None:
    class _StubClassifier:
        async def run(self, batch, client_dna, icp_description, cost_tracker=None):
            return Stage1AClassificationBatchResponse(
                items=[
                    Stage1AClassificationItem(
                        company_name="Nashville Analytics, LLC",
                        domain="nashvilleanalytics.com",
                        business_model="CONSULTING_COMPETITOR",
                        classification_reason="Sells custom data engineering and BI consulting dev hours.",
                    ),
                    Stage1AClassificationItem(
                        company_name="Scalesology",
                        domain="scalesology.com",
                        business_model="CONSULTING_COMPETITOR",
                        classification_reason="Sells analytics, BI frameworks, and custom SQL delivery.",
                    ),
                    Stage1AClassificationItem(
                        company_name="Rival BI",
                        domain="rivalbi.com",
                        business_model="SAAS_COMPETITOR",
                        classification_reason="Self-serve AI BI dashboard SaaS competing with client.",
                    ),
                    Stage1AClassificationItem(
                        company_name="Working Planet Marketing Group",
                        domain="workingplanet.com",
                        business_model="BUYER",
                        classification_reason="Performance marketing agency consuming analytics internally.",
                    ),
                ]
            )

    dna = ClientDNA(
        product_summary="AI-powered natural-language BI platform.",
        core_value_prop="Instant dashboards without SQL.",
        target_buyer_titles=["CEO", "Marketing Director"],
        proof_points=[],
    )
    leads = [
        {"company_name": "Nashville Analytics, LLC", "domain": "nashvilleanalytics.com"},
        {"company_name": "Scalesology", "domain": "scalesology.com"},
        {"company_name": "Rival BI", "domain": "rivalbi.com"},
        {"company_name": "Working Planet Marketing Group", "domain": "workingplanet.com"},
    ]

    buyers, rejected = asyncio.run(
        run_stage1a_business_model_gate(
            leads,
            dna,
            "SMB marketing and consulting buyers",
            classifier=_StubClassifier(),  # type: ignore[arg-type]
        )
    )

    assert [b["company_name"] for b in buyers] == ["Working Planet Marketing Group"]
    assert len(rejected) == 3
    for r in rejected:
        assert r["is_competitor"] is True
        assert r["icp_fit_score"] == 0
        assert r["business_model"] in ("CONSULTING_COMPETITOR", "SAAS_COMPETITOR")

    # Defense-in-depth inside Stage 1B if a CONSULTING_COMPETITOR ever carries non-zero sub-scores
    forced = apply_stage1b_grounding_gate(
        {"company_name": "Scalesology", "domain": "scalesology.com", "context_text": ""},
        Stage1ScoreItem(
            company_name="Scalesology",
            domain="scalesology.com",
            business_model="CONSULTING_COMPETITOR",
            profile_fit=2,
            stack_or_need_fit=3,
            buying_signal=3,
            reachability=2,
            icp_fit_score=10,
            is_competitor=False,
        ),
    )
    assert forced["is_competitor"] is True
    assert forced["icp_fit_score"] == 0


def test_fix3_verbatim_evidence_and_case_study_rejection() -> None:
    assert is_client_proof_url("https://agency.com/case-study/retail-brand") is True
    assert is_client_proof_url("https://agency.com/case-studies") is True
    assert is_client_proof_url("https://agency.com/clients/acme") is True
    assert is_client_proof_url("https://agency.com/about") is False

    # Even if /case-study or /clients appears in allowed_urls, validate_grounded_url rejects it
    url_out, unverified = validate_grounded_url(
        "https://agency.com/case-study/retail-brand",
        ["https://agency.com/case-study/retail-brand", "https://agency.com/"],
    )
    assert url_out == ""
    assert unverified is True

    assert (
        is_client_claim_misattribution(
            "Case study: grew client revenue by 320% to $4M ARR.",
            "https://agency.com/",
        )
        is True
    )

    source_text = (
        "Working Planet uses GA4, Google Sheets, and Stripe for profit attribution across client accounts."
    )
    ok_valid, valid_url, reason_valid = verify_verbatim_evidence(
        "Working Planet uses GA4, Google Sheets, and Stripe for profit attribution across client accounts.",
        "https://workingplanet.com/",
        [source_text],
        ["https://workingplanet.com/"],
    )
    assert ok_valid is True
    assert valid_url == "https://workingplanet.com/"
    assert reason_valid == ""

    # Paraphrased / hallucinated quote fails verbatim check
    ok_fake, _, _ = verify_verbatim_evidence(
        "Working Planet raised $25M Series B last month.",
        "https://workingplanet.com/",
        [source_text],
        ["https://workingplanet.com/"],
    )
    assert ok_fake is False

    # Stage 1B strips buying_signal when claim comes from /case-study or lacks verbatim match
    lead = {
        "company_name": "Charly Agency",
        "domain": "charlyagency.com",
        "source_url": "https://charlyagency.com/",
        "context_text": source_text,
        "needs_stage2_search": False,
    }
    bad_stage1b = apply_stage1b_grounding_gate(
        lead,
        Stage1ScoreItem(
            company_name="Charly Agency",
            domain="charlyagency.com",
            business_model="BUYER",
            profile_fit=2,
            stack_or_need_fit=3,
            buying_signal=3,
            reachability=1,
            icp_fit_score=9,
            evidence_quote="Grew client revenue by 250% in Q2.",
            trigger_source_url="https://charlyagency.com/case-study/ecomm",
            why_this_lead="Agency claims 250% revenue growth on /case-study/ecomm.",
        ),
    )
    assert bad_stage1b["buying_signal"] == 0
    assert bad_stage1b["icp_fit_score"] == 6  # Drops below Tier-1 (<7)
    assert bad_stage1b["evidence_quote"] == ""
    assert bad_stage1b["trigger_source_url"] == ""

    # Valid verbatim evidence + grounded non-case-study URL preserves Tier-1 score
    good_stage1b = apply_stage1b_grounding_gate(
        {
            "company_name": "Working Planet Marketing Group",
            "domain": "workingplanet.com",
            "source_url": "https://workingplanet.com/",
            "context_text": source_text,
            "needs_stage2_search": False,
        },
        Stage1ScoreItem(
            company_name="Working Planet Marketing Group",
            domain="workingplanet.com",
            business_model="BUYER",
            profile_fit=2,
            stack_or_need_fit=3,
            buying_signal=2,
            reachability=2,
            icp_fit_score=9,
            evidence_quote="Working Planet uses GA4, Google Sheets, and Stripe for profit attribution across client accounts.",
            trigger_source_url="https://workingplanet.com/",
            why_this_lead="Uses GA4, Google Sheets, and Stripe for profit attribution.",
        ),
    )
    assert good_stage1b["buying_signal"] == 2
    assert good_stage1b["icp_fit_score"] == 9
    assert good_stage1b["trigger_source_url"] == "https://workingplanet.com/"
