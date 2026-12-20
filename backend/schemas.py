"""Pydantic v2 schemas for the 4-stage AI SDR funnel and FastAPI endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ReplyTriageCategory = Literal[
    "INTERESTED",
    "SOFT_OBJECTION",
    "REFERRAL",
    "OOO",
    "UNSUBSCRIBE",
]

BusinessModelClass = Literal[
    "BUYER",
    "CONSULTING_COMPETITOR",
    "SAAS_COMPETITOR",
]


class Stage1AClassificationItem(BaseModel):
    company_name: str
    domain: str = ""
    business_model: BusinessModelClass = "BUYER"
    classification_reason: str = ""


class Stage1AClassificationBatchResponse(BaseModel):
    items: list[Stage1AClassificationItem]


class ClientDNA(BaseModel):
    product_summary: str
    core_value_prop: str
    target_buyer_titles: list[str]
    proof_points: list[str]


class Stage1ScoreItem(BaseModel):
    company_name: str
    domain: str = ""
    business_model: BusinessModelClass = "BUYER"
    profile_fit: int = Field(default=0, ge=0, le=2)
    stack_or_need_fit: int = Field(default=0, ge=0, le=3)
    buying_signal: int = Field(default=0, ge=0, le=3)
    reachability: int = Field(default=0, ge=0, le=2)
    icp_fit_score: int = Field(default=0, ge=0, le=10)
    is_competitor: bool = False
    disqualified_reason: str = ""
    why_this_lead: str = ""
    evidence_quote: str = ""
    trigger_source_url: str = ""
    target_persona_title: str = "Founder / CEO"


class Stage1BatchResponse(BaseModel):
    items: list[Stage1ScoreItem]


class AccountResearch(BaseModel):
    company_name: str
    domain: str
    business_model: BusinessModelClass = "BUYER"
    icp_fit_score: int = Field(ge=0, le=10)
    profile_fit: int = Field(default=0, ge=0, le=2)
    stack_or_need_fit: int = Field(default=0, ge=0, le=3)
    buying_signal: int = Field(default=0, ge=0, le=3)
    reachability: int = Field(default=0, ge=0, le=2)
    is_competitor: bool = False
    disqualified_reason: str = ""
    why_this_lead: str = ""
    evidence_quote: str = ""
    fit_reasoning: str = ""
    verified_buying_trigger: str = ""
    trigger_source_url: str = ""
    unverified_trigger: bool = False
    likely_pain_point: str = ""
    recommended_angle: str = ""
    target_persona_title: str = "Founder / CEO"


class OutreachSequence(BaseModel):
    email_1_subject: str
    email_1_body: str
    email_2_followup: str
    email_3_breakup: str
    linkedin_connection_note: str
    linkedin_dm_followup: str


class ReplyTriageOutput(BaseModel):
    category: ReplyTriageCategory
    confidence: float = Field(ge=0.0, le=1.0)
    recommended_action: str
    crm_stage_update: str
    drafted_reply: str


class ExtractIcpRequest(BaseModel):
    client_url: str = Field(min_length=3)
    client_name: str | None = None


class RunMissionRequest(BaseModel):
    client_url: str
    client_name: str | None = None
    icp_description: str = ""
    target_companies: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    max_deep_research: int = Field(default=20, ge=1, le=100)
    use_jev_prefilter: bool = False
    booking_link: str = "https://cal.com/seshank-ai-labs/15min"
    staged_leads: list[dict[str, Any]] | None = None


class ApproveProspectRequest(BaseModel):
    approved: bool = True


class TriageReplyRequest(BaseModel):
    reply_text: str = Field(min_length=1)
    prospect_name: str | None = None
    company_name: str | None = None
    booking_link: str = "https://cal.com/seshank-ai-labs/15min"


class SendEmailRequest(BaseModel):
    prospect_id: int | None = None
    to_email: str = Field(min_length=3)
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)
    reply_to_message_id: str | None = None
