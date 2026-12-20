"""SQLite persistence layer (WAL mode + write lock) for missions, jobs, quotas, and prospects."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent / "sdr.db"
DB_WRITE_LOCK = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def init_db() -> None:
    """Create SQLite tables and run idempotent column migrations."""
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS missions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_url TEXT NOT NULL,
                    client_name TEXT NOT NULL,
                    icp_description TEXT NOT NULL DEFAULT '',
                    client_dna_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'running',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mission_jobs (
                    mission_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL DEFAULT 'running',
                    stage TEXT NOT NULL DEFAULT 'initializing',
                    processed INTEGER NOT NULL DEFAULT 0,
                    total INTEGER NOT NULL DEFAULT 0,
                    rejected_count INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                    error_message TEXT,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (mission_id) REFERENCES missions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS api_usage_logs (
                    usage_date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    calls_count INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (usage_date, provider)
                );

                CREATE TABLE IF NOT EXISTS prospects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id INTEGER NOT NULL,
                    company_name TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    icp_fit_score INTEGER NOT NULL,
                    business_model TEXT NOT NULL DEFAULT 'BUYER',
                    profile_fit INTEGER NOT NULL DEFAULT 0,
                    stack_or_need_fit INTEGER NOT NULL DEFAULT 0,
                    buying_signal INTEGER NOT NULL DEFAULT 0,
                    reachability INTEGER NOT NULL DEFAULT 0,
                    is_competitor INTEGER NOT NULL DEFAULT 0,
                    disqualified_reason TEXT NOT NULL DEFAULT '',
                    why_this_lead TEXT NOT NULL DEFAULT '',
                    evidence_quote TEXT NOT NULL DEFAULT '',
                    fit_reasoning TEXT NOT NULL,
                    verified_buying_trigger TEXT NOT NULL,
                    trigger_source_url TEXT NOT NULL,
                    unverified_trigger INTEGER NOT NULL DEFAULT 0,
                    likely_pain_point TEXT NOT NULL,
                    recommended_angle TEXT NOT NULL,
                    target_persona_title TEXT NOT NULL,
                    email_1_subject TEXT NOT NULL,
                    email_1_body TEXT NOT NULL,
                    email_2_followup TEXT NOT NULL,
                    email_3_breakup TEXT NOT NULL,
                    linkedin_connection_note TEXT NOT NULL,
                    linkedin_dm_followup TEXT NOT NULL,
                    compliance_passed INTEGER NOT NULL DEFAULT 1,
                    compliance_notes TEXT NOT NULL DEFAULT '',
                    contact_name TEXT NOT NULL DEFAULT '',
                    verified_email TEXT NOT NULL DEFAULT '',
                    email_verification_status TEXT NOT NULL DEFAULT '',
                    approved INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'DRAFT',
                    sent_to_email TEXT,
                    sent_at TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (mission_id) REFERENCES missions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS reply_triages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prospect_name TEXT,
                    company_name TEXT,
                    reply_text TEXT NOT NULL,
                    category TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    recommended_action TEXT NOT NULL,
                    crm_stage_update TEXT NOT NULL,
                    drafted_reply TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

            # Safe migrations for pre-existing sdr.db files
            mission_cols = {r["name"] for r in conn.execute("PRAGMA table_info(missions)").fetchall()}
            if "icp_description" not in mission_cols:
                conn.execute("ALTER TABLE missions ADD COLUMN icp_description TEXT NOT NULL DEFAULT ''")

            prospect_cols = {r["name"] for r in conn.execute("PRAGMA table_info(prospects)").fetchall()}
            migrations = {
                "business_model": "TEXT NOT NULL DEFAULT 'BUYER'",
                "profile_fit": "INTEGER NOT NULL DEFAULT 0",
                "stack_or_need_fit": "INTEGER NOT NULL DEFAULT 0",
                "buying_signal": "INTEGER NOT NULL DEFAULT 0",
                "reachability": "INTEGER NOT NULL DEFAULT 0",
                "is_competitor": "INTEGER NOT NULL DEFAULT 0",
                "disqualified_reason": "TEXT NOT NULL DEFAULT ''",
                "why_this_lead": "TEXT NOT NULL DEFAULT ''",
                "evidence_quote": "TEXT NOT NULL DEFAULT ''",
                "unverified_trigger": "INTEGER NOT NULL DEFAULT 0",
                "compliance_passed": "INTEGER NOT NULL DEFAULT 1",
                "compliance_notes": "TEXT NOT NULL DEFAULT ''",
                "contact_name": "TEXT NOT NULL DEFAULT ''",
                "verified_email": "TEXT NOT NULL DEFAULT ''",
                "email_verification_status": "TEXT NOT NULL DEFAULT ''",
                "status": "TEXT NOT NULL DEFAULT 'DRAFT'",
                "sent_to_email": "TEXT",
                "sent_at": "TEXT",
            }
            for col, col_def in migrations.items():
                if col not in prospect_cols:
                    conn.execute(f"ALTER TABLE prospects ADD COLUMN {col} {col_def}")


def create_mission(
    client_url: str,
    client_name: str,
    icp_description: str = "",
    client_dna: dict[str, Any] | None = None,
    status: str = "running",
) -> int:
    """Insert a new mission + job tracker row and return mission_id."""
    now = _utc_now()
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO missions (client_url, client_name, icp_description, client_dna_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    client_url,
                    client_name,
                    icp_description,
                    json.dumps(client_dna or {}),
                    status,
                    now,
                ),
            )
            mission_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO mission_jobs (mission_id, status, stage, processed, total, rejected_count, estimated_cost_usd, updated_at)
                VALUES (?, ?, 'initializing', 0, 0, 0, 0.0, ?)
                """,
                (mission_id, status, now),
            )
            return mission_id


def update_mission_dna_and_status(
    mission_id: int,
    client_dna: dict[str, Any] | None = None,
    status: str | None = None,
) -> None:
    """Update stored ClientDNA JSON and/or mission status."""
    with DB_WRITE_LOCK:
        with _connect() as conn:
            if client_dna is not None and status is not None:
                conn.execute(
                    "UPDATE missions SET client_dna_json = ?, status = ? WHERE id = ?",
                    (json.dumps(client_dna), status, mission_id),
                )
            elif client_dna is not None:
                conn.execute(
                    "UPDATE missions SET client_dna_json = ? WHERE id = ?",
                    (json.dumps(client_dna), mission_id),
                )
            elif status is not None:
                conn.execute(
                    "UPDATE missions SET status = ? WHERE id = ?",
                    (status, mission_id),
                )


def update_mission_job(
    mission_id: int,
    *,
    status: str | None = None,
    stage: str | None = None,
    processed: int | None = None,
    total: int | None = None,
    rejected_count: int | None = None,
    estimated_cost_usd: float | None = None,
    error_message: str | None = None,
) -> None:
    """Update live background progress for a mission."""
    updates: list[str] = ["updated_at = ?"]
    params: list[Any] = [_utc_now()]

    if status is not None:
        updates.append("status = ?")
        params.append(status)
    if stage is not None:
        updates.append("stage = ?")
        params.append(stage)
    if processed is not None:
        updates.append("processed = ?")
        params.append(processed)
    if total is not None:
        updates.append("total = ?")
        params.append(total)
    if rejected_count is not None:
        updates.append("rejected_count = ?")
        params.append(rejected_count)
    if estimated_cost_usd is not None:
        updates.append("estimated_cost_usd = ?")
        params.append(round(estimated_cost_usd, 6))
    if error_message is not None:
        updates.append("error_message = ?")
        params.append(error_message)

    params.append(mission_id)
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.execute(
                f"UPDATE mission_jobs SET {', '.join(updates)} WHERE mission_id = ?",
                params,
            )


def get_mission_job(mission_id: int) -> dict[str, Any] | None:
    """Return live progress record for mission_id."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM mission_jobs WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()
    return dict(row) if row else None


def is_mission_cancelled(mission_id: int) -> bool:
    """Return True if user requested cancellation for mission_id."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT status FROM mission_jobs WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()
    return bool(row and row["status"] == "cancelled")


def cancel_mission_job(mission_id: int, cost_usd: float | None = None) -> dict[str, Any] | None:
    """Mark a mission and its job row as cancelled while preserving partial saved prospects."""
    now = _utc_now()
    with DB_WRITE_LOCK:
        with _connect() as conn:
            exists = conn.execute("SELECT 1 FROM mission_jobs WHERE mission_id = ?", (mission_id,)).fetchone()
            if not exists:
                return None
            conn.execute("UPDATE missions SET status = 'cancelled' WHERE id = ?", (mission_id,))
            if cost_usd is not None:
                conn.execute(
                    """
                    UPDATE mission_jobs
                    SET status = 'cancelled', stage = 'cancelled', estimated_cost_usd = ?,
                        error_message = 'Stopped by user', updated_at = ?
                    WHERE mission_id = ?
                    """,
                    (round(cost_usd, 6), now, mission_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE mission_jobs
                    SET status = 'cancelled', stage = 'cancelled',
                        error_message = 'Stopped by user', updated_at = ?
                    WHERE mission_id = ?
                    """,
                    (now, mission_id),
                )
            row = conn.execute("SELECT * FROM mission_jobs WHERE mission_id = ?", (mission_id,)).fetchone()
    return dict(row) if row else None


def get_daily_usage(provider: str) -> dict[str, Any]:
    """Return today's (UTC) usage count and cost for provider."""
    today = _utc_today()
    with _connect() as conn:
        row = conn.execute(
            "SELECT calls_count, estimated_cost_usd FROM api_usage_logs WHERE usage_date = ? AND provider = ?",
            (today, provider),
        ).fetchone()
    if not row:
        return {"usage_date": today, "provider": provider, "calls_count": 0, "estimated_cost_usd": 0.0}
    return {
        "usage_date": today,
        "provider": provider,
        "calls_count": int(row["calls_count"]),
        "estimated_cost_usd": float(row["estimated_cost_usd"]),
    }


def increment_api_usage(provider: str, calls: int = 1, cost_usd: float = 0.0) -> dict[str, Any]:
    """Atomically increment daily API calls and cost in SQLite."""
    today = _utc_today()
    with DB_WRITE_LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO api_usage_logs (usage_date, provider, calls_count, estimated_cost_usd)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(usage_date, provider) DO UPDATE SET
                    calls_count = calls_count + excluded.calls_count,
                    estimated_cost_usd = estimated_cost_usd + excluded.estimated_cost_usd
                """,
                (today, provider, calls, cost_usd),
            )
            row = conn.execute(
                "SELECT calls_count, estimated_cost_usd FROM api_usage_logs WHERE usage_date = ? AND provider = ?",
                (today, provider),
            ).fetchone()
    return {
        "usage_date": today,
        "provider": provider,
        "calls_count": int(row["calls_count"]) if row else calls,
        "estimated_cost_usd": float(row["estimated_cost_usd"]) if row else cost_usd,
    }


def get_all_daily_usage() -> dict[str, dict[str, Any]]:
    """Return all providers' UTC daily usage keyed by provider."""
    today = _utc_today()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT provider, calls_count, estimated_cost_usd FROM api_usage_logs WHERE usage_date = ?",
            (today,),
        ).fetchall()
    return {
        r["provider"]: {
            "calls_count": int(r["calls_count"]),
            "estimated_cost_usd": round(float(r["estimated_cost_usd"]), 6),
        }
        for r in rows
    }


def is_company_locked_or_sent(company_name: str, domain: str = "") -> tuple[bool, str]:
    """Check DNC & Dedupe lock for SENT or DNC accounts in sdr.db."""
    cname = company_name.strip().lower()
    dom = domain.strip().lower()
    with _connect() as conn:
        if dom:
            row = conn.execute(
                """
                SELECT status, company_name FROM prospects
                WHERE status IN ('SENT', 'DNC')
                  AND (LOWER(company_name) = ? OR LOWER(domain) = ?)
                LIMIT 1
                """,
                (cname, dom),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT status, company_name FROM prospects
                WHERE status IN ('SENT', 'DNC') AND LOWER(company_name) = ?
                LIMIT 1
                """,
                (cname,),
            ).fetchone()
    if row:
        return True, f"Skipped by DNC/Dedupe lock ({row['company_name']} already {row['status']})"
    return False, ""


def insert_prospect(mission_id: int, prospect_data: dict[str, Any]) -> int:
    """Insert a prospect row and return its ID."""
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO prospects (
                    mission_id, company_name, domain, icp_fit_score, business_model,
                    profile_fit, stack_or_need_fit, buying_signal, reachability,
                    is_competitor, disqualified_reason, why_this_lead, evidence_quote,
                    fit_reasoning, verified_buying_trigger, trigger_source_url,
                    unverified_trigger, likely_pain_point, recommended_angle,
                    target_persona_title, email_1_subject, email_1_body,
                    email_2_followup, email_3_breakup, linkedin_connection_note,
                    linkedin_dm_followup, compliance_passed, compliance_notes,
                    contact_name, verified_email, email_verification_status,
                    approved, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    mission_id,
                    prospect_data["company_name"],
                    prospect_data.get("domain", ""),
                    int(prospect_data.get("icp_fit_score", 0)),
                    prospect_data.get("business_model", "BUYER"),
                    int(prospect_data.get("profile_fit", 0)),
                    int(prospect_data.get("stack_or_need_fit", 0)),
                    int(prospect_data.get("buying_signal", 0)),
                    int(prospect_data.get("reachability", 0)),
                    1 if prospect_data.get("is_competitor") else 0,
                    prospect_data.get("disqualified_reason", ""),
                    prospect_data.get("why_this_lead", ""),
                    prospect_data.get("evidence_quote", ""),
                    prospect_data.get("fit_reasoning", ""),
                    prospect_data.get("verified_buying_trigger", ""),
                    prospect_data.get("trigger_source_url", ""),
                    1 if prospect_data.get("unverified_trigger") else 0,
                    prospect_data.get("likely_pain_point", ""),
                    prospect_data.get("recommended_angle", ""),
                    prospect_data.get("target_persona_title", "Founder / CEO"),
                    prospect_data.get("email_1_subject", ""),
                    prospect_data.get("email_1_body", ""),
                    prospect_data.get("email_2_followup", ""),
                    prospect_data.get("email_3_breakup", ""),
                    prospect_data.get("linkedin_connection_note", ""),
                    prospect_data.get("linkedin_dm_followup", ""),
                    1 if prospect_data.get("compliance_passed", True) else 0,
                    prospect_data.get("compliance_notes", ""),
                    prospect_data.get("contact_name", ""),
                    prospect_data.get("verified_email", ""),
                    prospect_data.get("email_verification_status", ""),
                    prospect_data.get("status", "DRAFT"),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)


def _hydrate_prospect(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["approved"] = bool(item.get("approved"))
    item["is_competitor"] = bool(item.get("is_competitor"))
    item["unverified_trigger"] = bool(item.get("unverified_trigger"))
    item["compliance_passed"] = bool(item.get("compliance_passed", 1))
    return item


def list_missions() -> list[dict[str, Any]]:
    """Return all missions ordered newest first with prospect counts and job status."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT
                m.id, m.client_url, m.client_name, m.icp_description, m.client_dna_json, m.status, m.created_at,
                COUNT(p.id) AS prospect_count,
                COALESCE(SUM(p.approved), 0) AS approved_count,
                mj.stage AS job_stage,
                mj.processed AS job_processed,
                mj.total AS job_total,
                mj.rejected_count AS job_rejected_count,
                mj.estimated_cost_usd AS job_cost_usd
            FROM missions m
            LEFT JOIN prospects p ON p.mission_id = m.id
            LEFT JOIN mission_jobs mj ON mj.mission_id = m.id
            GROUP BY m.id
            ORDER BY m.id DESC
            """
        ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["client_dna"] = json.loads(item.pop("client_dna_json") or "{}")
        result.append(item)
    return result


def get_mission_detail(mission_id: int) -> dict[str, Any] | None:
    """Return a single mission, its job status, and its prospects."""
    with _connect() as conn:
        mission_row = conn.execute(
            "SELECT * FROM missions WHERE id = ?",
            (mission_id,),
        ).fetchone()
        if not mission_row:
            return None
        prospect_rows = conn.execute(
            "SELECT * FROM prospects WHERE mission_id = ? ORDER BY icp_fit_score DESC, id ASC",
            (mission_id,),
        ).fetchall()
        job_row = conn.execute(
            "SELECT * FROM mission_jobs WHERE mission_id = ?",
            (mission_id,),
        ).fetchone()

    mission = dict(mission_row)
    mission["client_dna"] = json.loads(mission.pop("client_dna_json") or "{}")
    mission["prospects"] = [_hydrate_prospect(r) for r in prospect_rows]
    mission["job"] = dict(job_row) if job_row else None
    return mission


def get_prospect(prospect_id: int) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM prospects WHERE id = ?", (prospect_id,)).fetchone()
    return _hydrate_prospect(row) if row else None


def set_prospect_approval(prospect_id: int, approved: bool) -> dict[str, Any] | None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                "UPDATE prospects SET approved = ? WHERE id = ?",
                (1 if approved else 0, prospect_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM prospects WHERE id = ?", (prospect_id,)).fetchone()
    return _hydrate_prospect(row) if row else None


def set_prospect_dnc(prospect_id: int) -> dict[str, Any] | None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                "UPDATE prospects SET status = 'DNC', approved = 0 WHERE id = ?",
                (prospect_id,),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM prospects WHERE id = ?", (prospect_id,)).fetchone()
    return _hydrate_prospect(row) if row else None


def mark_prospect_sent(prospect_id: int, to_email: str, sent_at: str) -> dict[str, Any] | None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                "UPDATE prospects SET status = 'SENT', approved = 1, sent_to_email = ?, sent_at = ? WHERE id = ?",
                (to_email, sent_at, prospect_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM prospects WHERE id = ?", (prospect_id,)).fetchone()
    return _hydrate_prospect(row) if row else None


def update_prospect_enriched_email(
    prospect_id: int,
    contact_name: str,
    verified_email: str,
    email_verification_status: str,
) -> dict[str, Any] | None:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                """
                UPDATE prospects
                SET contact_name = ?, verified_email = ?, email_verification_status = ?
                WHERE id = ?
                """,
                (contact_name, verified_email, email_verification_status, prospect_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM prospects WHERE id = ?", (prospect_id,)).fetchone()
    return _hydrate_prospect(row) if row else None


def get_mission_prospects(mission_id: int, scope: str = "all") -> list[dict[str, Any]] | None:
    with _connect() as conn:
        exists = conn.execute("SELECT 1 FROM missions WHERE id = ?", (mission_id,)).fetchone()
        if not exists:
            return None
        if scope == "approved":
            rows = conn.execute(
                """
                SELECT * FROM prospects
                WHERE mission_id = ? AND approved = 1 AND status != 'DNC'
                ORDER BY icp_fit_score DESC, id ASC
                """,
                (mission_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM prospects WHERE mission_id = ? ORDER BY icp_fit_score DESC, id ASC",
                (mission_id,),
            ).fetchall()
    return [_hydrate_prospect(r) for r in rows]


def get_sent_and_dnc_ledger() -> list[dict[str, Any]]:
    """Return all SENT and DNC prospects across missions in sdr.db."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT
                p.id, p.mission_id, p.company_name, p.domain, p.contact_name,
                p.verified_email, p.sent_to_email, p.status, p.sent_at, p.created_at,
                m.client_url
            FROM prospects p
            LEFT JOIN missions m ON m.id = p.mission_id
            WHERE p.status IN ('SENT', 'DNC')
            ORDER BY COALESCE(p.sent_at, p.created_at) DESC, p.id DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def save_triage_result(
    prospect_name: str | None,
    company_name: str | None,
    reply_text: str,
    triage: dict[str, Any],
) -> int:
    with DB_WRITE_LOCK:
        with _connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reply_triages (
                    prospect_name, company_name, reply_text, category, confidence,
                    recommended_action, crm_stage_update, drafted_reply, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prospect_name,
                    company_name,
                    reply_text,
                    triage["category"],
                    float(triage["confidence"]),
                    triage["recommended_action"],
                    triage["crm_stage_update"],
                    triage["drafted_reply"],
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)
