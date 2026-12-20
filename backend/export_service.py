"""Client-ready CSV and Word (.docx) export builders for mission deliverables."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any, Callable

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor


def mission_filename_slug(mission: dict[str, Any]) -> str:
    """Return a filesystem-safe slug derived from mission client URL or name."""
    raw = (mission.get("client_url") or mission.get("client_name") or f"mission_{mission.get('id', 'export')}").strip()
    cleaned = re.sub(r"^https?://(www\.)?", "", raw, flags=re.IGNORECASE).split("/")[0]
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", cleaned).strip("_").lower()
    return slug or f"mission_{mission.get('id', 'export')}"


def split_qualified_and_rejected(
    prospects: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition mission prospects into Tier-1 qualified (>=7, non-competitor) and rejected."""
    qualified: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for p in prospects:
        if int(p.get("icp_fit_score", 0)) >= 7 and not bool(p.get("is_competitor")):
            qualified.append(p)
        else:
            rejected.append(p)
    return qualified, rejected


def _resolve_email(p: dict[str, Any]) -> str:
    return (p.get("verified_email") or p.get("sent_to_email") or "").strip()


def _funnel_status(p: dict[str, Any]) -> str:
    if bool(p.get("is_competitor")):
        return "Competitor"
    if int(p.get("icp_fit_score", 0)) >= 7:
        return "Tier-1 Qualified"
    return "Filtered"


CLIENT_CSV_SPEC: list[tuple[str, Callable[[dict[str, Any]], Any]]] = [
    ("Company Name", lambda p: p.get("company_name", "")),
    ("Website / Domain", lambda p: p.get("domain", "")),
    ("Funnel Status", _funnel_status),
    ("Decision Maker", lambda p: p.get("contact_name", "")),
    ("Target Title", lambda p: p.get("target_persona_title", "")),
    ("Work Email", _resolve_email),
    ("Email Verification", lambda p: p.get("email_verification_status", "")),
    ("ICP Fit Score (/10)", lambda p: p.get("icp_fit_score", 0)),
    ("Profile Fit (0-2)", lambda p: p.get("profile_fit", 0)),
    ("Stack / Need Fit (0-3)", lambda p: p.get("stack_or_need_fit", 0)),
    ("Buying Signal (0-3)", lambda p: p.get("buying_signal", 0)),
    ("Reachability (0-2)", lambda p: p.get("reachability", 0)),
    ("Evidence (Why This Lead)", lambda p: p.get("why_this_lead") or p.get("fit_reasoning", "")),
    ("Fit Reasoning", lambda p: p.get("fit_reasoning", "")),
    ("Verified Buying Trigger", lambda p: p.get("verified_buying_trigger", "")),
    ("Trigger Source URL", lambda p: p.get("trigger_source_url", "")),
    ("Trigger Status", lambda p: "Unverified" if p.get("unverified_trigger") else "Verified"),
    ("Likely Pain Point", lambda p: p.get("likely_pain_point", "")),
    ("Recommended Angle", lambda p: p.get("recommended_angle", "")),
    ("Email 1 Subject", lambda p: p.get("email_1_subject", "")),
    ("Email 1 Body", lambda p: p.get("email_1_body", "")),
    ("Email 2 Follow-up", lambda p: p.get("email_2_followup", "")),
    ("Email 3 Breakup", lambda p: p.get("email_3_breakup", "")),
    ("LinkedIn Connection Note", lambda p: p.get("linkedin_connection_note", "")),
    ("LinkedIn DM Follow-up", lambda p: p.get("linkedin_dm_followup", "")),
    ("Disqualification Reason", lambda p: p.get("disqualified_reason", "")),
]


def build_client_csv(prospects: list[dict[str, Any]], *, include_rejected: bool = False) -> str:
    """Build a clean, client-facing CSV with human-readable headers and zero internal DB columns."""
    qualified, rejected = split_qualified_and_rejected(prospects)
    rows_to_export = [*qualified, *rejected] if include_rejected else qualified
    spec = CLIENT_CSV_SPEC if include_rejected else [
        pair for pair in CLIENT_CSV_SPEC if pair[0] not in ("Funnel Status", "Disqualification Reason")
    ]

    output = io.StringIO()
    headers = [label for label, _ in spec]
    writer = csv.writer(output)
    writer.writerow(headers)
    for item in rows_to_export:
        writer.writerow([extractor(item) for _, extractor in spec])
    return output.getvalue()


def _shade_cell(cell: Any, hex_color: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell: Any, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _add_styled_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    col_widths: list[float] | None = None,
) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"

    hdr_cells = table.rows[0].cells
    for idx, title in enumerate(headers):
        cell = hdr_cells[idx]
        _shade_cell(cell, "18181B")
        _set_cell_margins(cell, top=90, bottom=90, left=110, right=110)
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(title)
        run.bold = True
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        if col_widths and idx < len(col_widths):
            cell.width = Inches(col_widths[idx])

    for r_idx, row_vals in enumerate(rows):
        row_cells = table.add_row().cells
        bg = "F4F4F5" if r_idx % 2 == 1 else "FFFFFF"
        for c_idx, val in enumerate(row_vals):
            cell = row_cells[c_idx]
            _shade_cell(cell, bg)
            _set_cell_margins(cell, top=70, bottom=70, left=110, right=110)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(str(val or ""))
            run.font.size = Pt(8.5)
            run.font.color.rgb = RGBColor(0x27, 0x27, 0x2A)
            if col_widths and c_idx < len(col_widths):
                cell.width = Inches(col_widths[c_idx])


def _add_labeled_block(doc: Document, label: str, text: str, *, accent: RGBColor | None = None) -> None:
    if not text:
        return
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(4)
    lbl = p.add_run(f"{label}: ")
    lbl.bold = True
    lbl.font.size = Pt(10)
    lbl.font.color.rgb = accent or RGBColor(0x18, 0x18, 0x1B)
    body = p.add_run(text)
    body.font.size = Pt(10)
    body.font.color.rgb = RGBColor(0x27, 0x27, 0x2A)


def _add_sequence_box(doc: Document, title: str, text: str, subject: str | None = None) -> None:
    if not text and not subject:
        return
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    cell = table.rows[0].cells[0]
    _shade_cell(cell, "FAFAFA")
    _set_cell_margins(cell, top=90, bottom=90, left=140, right=140)
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(3)
    hdr = p.add_run(title)
    hdr.bold = True
    hdr.font.size = Pt(9.5)
    hdr.font.color.rgb = RGBColor(0x05, 0x96, 0x69)

    if subject:
        sp = cell.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(3)
        slbl = sp.add_run("Subject: ")
        slbl.bold = True
        slbl.font.size = Pt(9.5)
        sval = sp.add_run(subject)
        sval.font.size = Pt(9.5)

    if text:
        bp = cell.add_paragraph()
        bp.paragraph_format.space_before = Pt(0)
        bp.paragraph_format.space_after = Pt(0)
        brun = bp.add_run(text)
        brun.font.size = Pt(9.5)
        brun.font.color.rgb = RGBColor(0x27, 0x27, 0x2A)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(3)


def build_client_docx(mission: dict[str, Any], *, include_rejected: bool = True) -> bytes:
    """Generate a client-ready Word (.docx) Lead Intelligence & Outbound Playbook."""
    doc = Document()

    for section in doc.sections:
        section.top_margin = Inches(0.7)
        section.bottom_margin = Inches(0.7)
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10)

    client_url = (mission.get("client_url") or "").strip()
    client_label = re.sub(r"^https?://(www\.)?", "", client_url).rstrip("/") or mission.get("client_name") or "Client"
    dna = mission.get("client_dna") or {}
    prospects = mission.get("prospects") or []
    qualified, rejected = split_qualified_and_rejected(prospects)
    competitors = [p for p in rejected if bool(p.get("is_competitor"))]
    filtered_low = [p for p in rejected if not bool(p.get("is_competitor"))]

    # Title
    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_after = Pt(2)
    t_run = title_p.add_run(f"B2B Lead Intelligence & Outbound Playbook — {client_label}")
    t_run.bold = True
    t_run.font.size = Pt(18)
    t_run.font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

    created_raw = (mission.get("created_at") or "")[:10] or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_after = Pt(10)
    m_run = meta_p.add_run(
        f"Client URL: {client_url or 'N/A'}  |  Mission #{mission.get('id', '')}  |  Generated: {created_raw}  |  Prepared by Seshank AI Labs"
    )
    m_run.font.size = Pt(9)
    m_run.font.color.rgb = RGBColor(0x52, 0x52, 0x5B)

    # 1. Executive Summary
    h1 = doc.add_heading("1. Executive Summary & Funnel Qualification", level=1)
    h1.runs[0].font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

    _add_labeled_block(doc, "Product Summary", (dna.get("product_summary") or "").strip())
    _add_labeled_block(doc, "Core Value Proposition", (dna.get("core_value_prop") or "").strip())
    if dna.get("target_buyer_titles"):
        _add_labeled_block(doc, "Target Buyer Titles", ", ".join(dna["target_buyer_titles"]))
    if mission.get("icp_description"):
        _add_labeled_block(doc, "Target ICP Criteria", mission["icp_description"].strip())

    _add_styled_table(
        doc,
        headers=["Accounts Evaluated", "Tier-1 Qualified (7+/10)", "Filtered (<7/10)", "Competitors Excluded"],
        rows=[[str(len(prospects)), str(len(qualified)), str(len(filtered_low)), str(len(competitors))]],
        col_widths=[1.75, 1.75, 1.75, 1.75],
    )

    doc.add_paragraph()

    # 2. Qualified Accounts Quick Reference
    h2 = doc.add_heading(f"2. Tier-1 Qualified Accounts ({len(qualified)})", level=1)
    h2.runs[0].font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

    if qualified:
        summary_rows = []
        for idx, p in enumerate(qualified, 1):
            contact = (p.get("contact_name") or "").strip() or "TBD"
            title = (p.get("target_persona_title") or "").strip()
            dm = f"{contact} ({title})" if title else contact
            summary_rows.append(
                [
                    str(idx),
                    p.get("company_name", ""),
                    p.get("domain", ""),
                    dm,
                    _resolve_email(p) or "Pending lookup",
                    f"{p.get('icp_fit_score', 0)}/10",
                ]
            )
        _add_styled_table(
            doc,
            headers=["#", "Company", "Domain", "Decision Maker", "Work Email", "Score"],
            rows=summary_rows,
            col_widths=[0.4, 1.45, 1.15, 1.75, 1.65, 0.6],
        )
    else:
        doc.add_paragraph("No accounts met the Tier-1 qualification threshold (>= 7/10) in this mission.")

    # 3. Account Intelligence & Ready-to-Send Sequences
    if qualified:
        doc.add_page_break()
        h3 = doc.add_heading("3. Account Intelligence Dossiers & Outreach Sequences", level=1)
        h3.runs[0].font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

        for idx, p in enumerate(qualified, 1):
            acct_h = doc.add_heading(
                f"{idx}. {p.get('company_name', '')} ({p.get('domain', '')}) — {p.get('icp_fit_score', 0)}/10",
                level=2,
            )
            acct_h.runs[0].font.color.rgb = RGBColor(0x05, 0x96, 0x69)

            score_line = (
                f"Profile {p.get('profile_fit', 0)}/2  |  "
                f"Stack/Need {p.get('stack_or_need_fit', 0)}/3  |  "
                f"Buying Signal {p.get('buying_signal', 0)}/3  |  "
                f"Reachability {p.get('reachability', 0)}/2"
            )
            email_val = _resolve_email(p) or "Lookup pending"
            email_status = (p.get("email_verification_status") or "").strip()
            email_display = f"{email_val} ({email_status})" if email_status else email_val
            contact_line = f"{p.get('contact_name') or 'TBD'} — {p.get('target_persona_title') or 'Decision Maker'}  |  {email_display}"

            _add_labeled_block(doc, "Score Breakdown", score_line)
            _add_labeled_block(doc, "Target Contact", contact_line)

            why_text = (p.get("why_this_lead") or "").strip()
            fit_text = (p.get("fit_reasoning") or "").strip()
            _add_labeled_block(doc, "Evidence (Why This Lead)", why_text or fit_text)
            if fit_text and fit_text != why_text:
                _add_labeled_block(doc, "Detailed Fit Reasoning", fit_text)

            trigger_text = (p.get("verified_buying_trigger") or "").strip()
            source_url = (p.get("trigger_source_url") or "").strip()
            if p.get("unverified_trigger"):
                trigger_display = f"[Unverified Trigger] {trigger_text}" if trigger_text else "[Unverified Trigger]"
            else:
                trigger_display = trigger_text
            if source_url:
                trigger_display = f"{trigger_display}\nSource URL: {source_url}"
            _add_labeled_block(
                doc,
                "Verified Buying Trigger",
                trigger_display,
                accent=RGBColor(0xB4, 0x53, 0x09),
            )
            _add_labeled_block(doc, "Likely Pain Point", (p.get("likely_pain_point") or "").strip())
            _add_labeled_block(doc, "Recommended Angle", (p.get("recommended_angle") or "").strip())

            seq_label = doc.add_paragraph()
            seq_label.paragraph_format.space_before = Pt(4)
            seq_label.paragraph_format.space_after = Pt(4)
            sr = seq_label.add_run("Ready-to-Send Multi-Channel Sequence")
            sr.bold = True
            sr.font.size = Pt(10.5)
            sr.font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

            _add_sequence_box(
                doc,
                "Email 1 (Initial Outreach)",
                (p.get("email_1_body") or "").strip(),
                subject=(p.get("email_1_subject") or "").strip(),
            )
            _add_sequence_box(doc, "Email 2 (Follow-up)", (p.get("email_2_followup") or "").strip())
            _add_sequence_box(doc, "Email 3 (Breakup)", (p.get("email_3_breakup") or "").strip())
            _add_sequence_box(doc, "LinkedIn Connection Note", (p.get("linkedin_connection_note") or "").strip())
            _add_sequence_box(doc, "LinkedIn DM Follow-up", (p.get("linkedin_dm_followup") or "").strip())

            if idx < len(qualified):
                doc.add_page_break()

    # 4. Appendix: Filtered & Competitor Exclusion Log
    if include_rejected and rejected:
        doc.add_page_break()
        h4 = doc.add_heading(f"4. Appendix: Filtered & Competitor Exclusion Log ({len(rejected)})", level=1)
        h4.runs[0].font.color.rgb = RGBColor(0x18, 0x18, 0x1B)

        rej_rows = []
        for p in rejected:
            status = "Competitor" if bool(p.get("is_competitor")) else "Filtered"
            reason = (p.get("disqualified_reason") or p.get("why_this_lead") or p.get("fit_reasoning") or "").strip()
            rej_rows.append(
                [
                    p.get("company_name", ""),
                    p.get("domain", ""),
                    f"{p.get('icp_fit_score', 0)}/10",
                    status,
                    reason,
                ]
            )
        _add_styled_table(
            doc,
            headers=["Company", "Domain", "Score", "Status", "Disqualification Reason"],
            rows=rej_rows,
            col_widths=[1.45, 1.2, 0.65, 0.85, 2.85],
        )

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.getvalue()
