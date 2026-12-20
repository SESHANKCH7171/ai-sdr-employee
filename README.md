# AI SDR Employee

An autonomous, budget-capped B2B Sales Development Representative (SDR) platform built with **FastAPI**, **Next.js 16**, **SQLite (WAL)**, and tiered **Mesh API** LLM routing. It ingests target company lists or CSVs, filters out noise and competitors through a multi-stage funnel, grounds every claim in verbatim evidence with zero-cost Python guardrails, generates compliant multi-channel outreach sequences, enriches decision-maker emails, sends emails via SMTP, and triages inbound IMAP replies.

---

## Agent Architecture & 4-Stage Funnel

Every mission runs inside a cancellable `asyncio` task backed by a `MissionCostTracker` circuit breaker (`MAX_MISSION_COST_USD`) and SQLite-enforced daily API quotas.

```mermaid
flowchart TD
    A[Input: Manual URLs / Names or CSV Upload] --> B["ClientDNAAgent<br/>Loads brand_memory.json or scrapes client site"]
    B --> C["Stage 0: Deterministic Sieve ($0, 0 API calls)<br/>Dedupe, DNC/SENT lock, user blacklist, CSV noise filter"]
    C --> D["Prefetch<br/>Free HTTP scrape of homepage & /about"]
    D --> E{"Stage 1A (Part 1): Optional Jev Prefilter<br/>Mesh /v1/evaluate (if enabled & >=100 leads or toggled)"}
    E -->|Keep| F["Stage 1A (Part 2): BusinessModelClassifierAgent<br/>BUYER vs CONSULTING_COMPETITOR vs SAAS_COMPETITOR"]
    E -->|Reject| R[Saved as REJECTED in sdr.db]
    F -->|Competitor| R
    F -->|BUYER| G["Stage 1B: BatchTriageAgent (15 leads/call)<br/>10-pt rubric + verbatim evidence & URL grounding"]
    G -->|"Score < 7 or Competitor"| R
    G -->|"Score >= 7 (capped at max_deep_research)"| H["Stage 2: AccountResearchAgent<br/>Bounded Semaphore(4) + SearchWaterfallClient"]
    H -->|"Score < 7 or Competitor"| R
    H -->|"Verified Tier-1 Survivor"| I["Stage 3: SequenceWriterAgent<br/>SOP-grounded 3-email + 2-LinkedIn sequence"]
    I --> J["Copy Compliance Gate<br/>Auto-retry once + deterministic fallback scrubber"]
    J --> K["Saved as DRAFT in sdr.db"]
    K --> L["Optional Enrichment: Apollo -> GetProspect -> MX Check"]
    L --> M["Human Approval -> Hostinger SMTP Send -> SENT Ledger"]
    M --> N["ReplyTriageAgent<br/>Hostinger IMAP Sync -> Classify & Draft Reply"]
```

### Core Agents ([backend/agents.py](backend/agents.py))

| Agent | Stage | Model Tier | Responsibility |
| --- | --- | --- | --- |
| **`ClientDNAAgent`** | Setup | `MESH_TRIAGE_MODEL` | Loads cached `data/brand_memory.json` (when host matches) or scrapes the client site to extract `product_summary`, `core_value_prop`, `target_buyer_titles`, and `proof_points`. |
| **`evaluate_lead_with_jev`** | Stage 1A (opt.) | `JEV_MODEL_ID` (`/v1/evaluate`) | High-recall bouncer for bulk runs (`>=100` leads or UI toggle) that drops high-confidence competitors and low-ICP leads before LLM batch scoring. |
| **`BusinessModelClassifierAgent`** | Stage 1A (gate) | `MESH_TRIAGE_MODEL` | Classifies every domain **before** ICP scoring into `BUYER`, `CONSULTING_COMPETITOR`, or `SAAS_COMPETITOR` (batches of 15). |
| **`BatchTriageAgent`** | Stage 1B | `MESH_TRIAGE_MODEL` | Scores `BUYER` leads (batches of 15) on a 10-point rubric: `profile_fit` (0–2), `stack_or_need_fit` (0–3), `buying_signal` (0–3), `reachability` (0–2). Requires verbatim `evidence_quote` + grounded `trigger_source_url`. |
| **`AccountResearchAgent`** | Stage 2 | `MESH_TRIAGE_MODEL` | Deeply verifies Tier-1 survivors using homepage/about scrapes plus targeted `SearchWaterfallClient` queries, enforcing business-model overrides and verbatim evidence checks. |
| **`SequenceWriterAgent`** | Stage 3 | `MESH_WRITER_MODEL` | Generates a 3-email + 2-LinkedIn sequence grounded in `data/master_sdr_sop.md`. Runs through the deterministic Copy Compliance Gate with 1 automatic rewrite retry and a fallback scrubber. |
| **`ReplyTriageAgent`** | Inbound | `MESH_TRIAGE_MODEL` | Classifies replies as `INTERESTED`, `SOFT_OBJECTION`, `REFERRAL`, `OOO`, or `UNSUBSCRIBE` with confidence score, CRM stage update, recommended action, and drafted reply. |

### Deterministic Guardrails ([backend/guardrails.py](backend/guardrails.py))

Zero-cost Python checks applied across all external data and LLM outputs:

- **Prompt Injection Fence (`wrap_untrusted`)**: Truncates external HTML/CSV/search snippets, strips nested tags, and wraps them in `<untrusted_web_data>...</untrusted_web_data>` with a strict passive-data system rule.
- **URL Grounding Gate (`validate_grounded_url`)**: Ensures every `trigger_source_url` matches an actual URL returned by scraping, CSV input, or search results.
- **Case Study / Proof Page Blocker (`is_client_proof_url` & `is_client_claim_misattribution`)**: Rejects claims scraped from `/case-study`, `/clients`, `/testimonials`, `/portfolio`, etc. so client results are never misattributed to the agency.
- **Verbatim Evidence Gate (`verify_verbatim_evidence`)**: Confirms `evidence_quote` is an exact normalized substring of the scraped/search/CSV corpus.
- **Copy Compliance Gate (`validate_sequence_compliance`)**: Enforces zero bracketed placeholders (`[...]`), zero em dashes (`—` / `--`), zero exclamation marks (`!`), banned buzzword checks, and strict length caps (`email_1_body <= 75w`, `email_2_followup <= 60w`, `email_3_breakup <= 50w`, `linkedin_connection_note <= 280 chars`, `linkedin_dm_followup <= 350 chars`).

### Cost Controls & API Waterfalls ([backend/quota.py](backend/quota.py), [backend/config.py](backend/config.py))

- **Daily SQLite Quota Caps (`api_usage_logs`)**:
  - Search Waterfall: `Tavily` (30/day) → `Serper` (75/day) → `SerpAPI` (3/day) → Direct scrape only.
  - Email Enrichment: `Apollo /v1/people/match` (10/day) → `GetProspect /v2/email/find` (10/day) → free DNS MX check (`deliverable` / `undeliverable` / `catch_all`).
- **Mission Cost Circuit Breaker**: `MissionCostTracker` halts a mission cleanly (`halted_budget`) if cumulative Mesh API spend reaches `MAX_MISSION_COST_USD` (default `0.50`).
- **Model Fallback**: Every `call_mesh_json_async` call validates output with Pydantic v2 and falls back to `MESH_FALLBACK_MODEL` on failure.

---

## Tech Stack & Project Structure

- **Backend**: Python, FastAPI, `httpx`, `beautifulsoup4`, `openai` SDK (pointed at Mesh API), `dnspython`, `python-docx` (exports), SQLite (WAL mode + thread write lock).
- **Frontend**: Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS v4, `lucide-react`.

```text
ai-sdr-employee/
├── backend/
│   ├── main.py            # FastAPI routes, CORS, lifespan DB init
│   ├── agents.py          # Tiered Mesh LLM agents + Jev prefilter + scraper
│   ├── funnel.py          # 4-stage async pipeline + CSV schema auto-detection
│   ├── guardrails.py      # Prompt fencing, URL/verbatim gates, copy compliance
│   ├── quota.py           # Daily SQLite quotas, search/email waterfalls, cost tracker
│   ├── database.py        # SQLite WAL persistence (missions, jobs, prospects, usage, triage)
│   ├── email_service.py   # Hostinger SMTP send + IMAP unread sync
│   ├── export_service.py  # Client CSV and Word (.docx) playbook generators
│   ├── schemas.py         # Pydantic v2 models for agents & API contracts
│   └── config.py          # Env settings, quota caps, token pricing
├── frontend/
│   └── src/app/page.tsx   # Control dashboard UI
├── scripts/
│   ├── scrape_jds.py      # Scrapes public LinkedIn SDR job descriptions
│   ├── synthesize_sop.py  # Generates data/master_sdr_sop.md & market stats
│   └── sync_brand_memory.py # Updates data/brand_memory.json
├── data/
│   ├── brand_memory.json
│   ├── brand_memory_history.jsonl
│   └── master_sdr_sop.md
├── output/
│   └── linkedin_market_stats.json
└── tests/
    ├── test_anti_hallucination.py
    ├── test_exports.py
    └── test_funnel.py
```

---

## Supported CSV Upload Schemas

`POST /api/upload-csv` auto-detects:
1. **`phantombuster_jobs`** — `jobId`, `jobTitle`, `companyName` (auto-hydrated if local enriched CSV exists)
2. **`sales_nav_people`** — `firstName` / `companyName` / `summary` or `profileUrl` / `companyName` / `title`
3. **`mideast_funded`** — `Company_Name`, `Funding_Stage`, `Technical_Focus`
4. **`verified_client_leads`** — `Target Company`, `Verified Domain`
5. **`generic_csv`** — case-insensitive fallback (`company_name` / `company` / `organization` / `account`)

---

## API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Health check and active Mesh model configuration |
| `GET` | `/api/quotas` | Daily API quota usage & today's Mesh spend |
| `GET` | `/api/preset-targets` | Top 15 hiring B2B companies from enriched CSV (if present) |
| `POST` | `/api/upload-csv` | Upload and auto-detect target lead CSV |
| `POST` | `/api/extract-icp` | Run `ClientDNAAgent` and return suggested ICP description |
| `POST` | `/api/run-mission` | Start the async 4-stage SDR funnel |
| `GET` | `/api/missions` | List all missions |
| `GET` | `/api/missions/{id}` | Mission details and prospects |
| `GET` | `/api/missions/{id}/status` | Live job progress, stage, cost, and quotas |
| `POST` | `/api/missions/{id}/cancel` | Cancel an in-flight mission and keep partial results |
| `PATCH` | `/api/prospects/{id}/approve` | Approve/unapprove a draft prospect |
| `PATCH` | `/api/prospects/{id}/dnc` | Mark prospect Do-Not-Contact |
| `POST` | `/api/prospects/{id}/enrich-email` | Find decision maker + Apollo/GetProspect match + MX check |
| `GET` | `/api/missions/{id}/export-csv` | Export CSV (`scope=all\|approved\|client`) |
| `GET` | `/api/missions/{id}/export-doc` | Export formatted `.docx` Lead Intelligence Playbook |
| `GET` | `/api/ledger` | View all `SENT` and `DNC` records |
| `GET` | `/api/ledger/export-csv` | Download `SENT`/`DNC` ledger as CSV |
| `POST` | `/api/send-email` | Send email via SMTP and mark prospect `SENT` |
| `POST` | `/api/triage-reply` | Classify a pasted reply and draft response |
| `GET` | `/api/inbox/sync` | Fetch unread IMAP emails and run `ReplyTriageAgent` on each |

---

## Environment Variables (`.env`)

Create a `.env` file in the project root (never commit it):

```env
# Mesh API (required for agents)
MESH_API_KEY=your_mesh_api_key
MESH_BASE_URL=https://api.meshapi.ai/v1
MESH_PRIMARY_MODEL=google/gemini-2.5-flash
MESH_TRIAGE_MODEL=google/gemini-2.5-flash
MESH_WRITER_MODEL=google/gemini-2.5-flash
MESH_FALLBACK_MODEL=openai/gpt-4o-mini
MAX_MISSION_COST_USD=0.50

# Optional Jev Stage 1A bouncer
ENABLE_JEV_STAGE1A=false
JEV_MODEL_ID=typesafe/jev-1.13

# Search waterfall (optional, used in order)
TAVILY_API_KEY=
SERPER_API_KEY=
SERPAPI_KEY=

# Email enrichment (optional)
APOLLO_API_KEY=
GETPROSPECT_API_KEY=

# SMTP / IMAP (required for sending & inbox sync)
SMTP_HOST=smtp.hostinger.com
SMTP_PORT=465
SMTP_USER=you@yourdomain.com
SMTP_PASSWORD=your_smtp_password
SMTP_FROM_NAME=Your Name
IMAP_HOST=imap.hostinger.com
IMAP_PORT=993
```

---

## Local Setup & Running

### 1. Backend (FastAPI)

```bash
source .venv/bin/activate
uvicorn backend.main:app --reload --port 8000
```

API docs available at `http://localhost:8000/docs`.

### 2. Frontend (Next.js)

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`.

### 3. Running Tests

```bash
pytest
```

Covers Stage 0 filtering, CSV schema detection, prompt injection fencing, URL/verbatim evidence gates, case-study misattribution rejection, competitor gating, copy compliance, and CSV/DOCX exports.

### 4. Utility Scripts

```bash
# Refresh brand & ICP memory
python scripts/sync_brand_memory.py

# Scrape public LinkedIn SDR job descriptions & synthesize Master SOP
python scripts/scrape_jds.py
python scripts/synthesize_sop.py
```

---

## Security Notes

- `.env`, SQLite files (`*.db`, `*.db-shm`, `*.db-wal`, `*.db-journal`), and scraped lead CSVs containing personal LinkedIn metadata are excluded via `.gitignore`.
- All external web/CSV content is fenced in `<untrusted_web_data>` tags before reaching any LLM prompt.
