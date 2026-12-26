# AI SDR Employee

An autonomous, budget-capped B2B Sales Development Representative (SDR) platform built with **FastAPI (v2.0.0)**, **LangGraph**, **Next.js 16**, **SQLite (WAL)**, and tiered **Mesh API** LLM routing. It ships both the **v1 4-stage async funnel** and a **v2 non-linear LangGraph multi-agent engine** (`backend/langgraph_v2.py`, mounted at `/api/v2` and runnable standalone). It ingests target company lists or CSVs (or runs zero-CSV discovery in v2), filters out noise and competitors, grounds every claim in verbatim evidence with zero-cost Python guardrails, generates compliant multi-channel outreach sequences, enriches and verifies decision-maker emails, sends emails via SMTP, and triages inbound IMAP replies.

---

## Agent Architecture & 4-Stage Funnel (v1)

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

## LangGraph Multi-Agent Architecture (v2)

`backend/langgraph_v2.py` provides a non-linear replacement-loop graph mounted into `backend/main.py` at `/api/v2` and runnable standalone. It persists to isolated `v2_*` tables inside `backend/sdr.db` (`v2_missions`, `v2_prospects`, `v2_api_usage_logs`) without altering v1 schemas.

> Note: The Next.js dashboard (`frontend/src/app/page.tsx`) currently connects only to the v1 endpoints; `/api/v2` is API-only for now.

```mermaid
flowchart TD
    A["Node 0: client_brain_node<br/>Builds ClientBrainSpec (ICP, connectors, disqualifiers, queries)"] --> B["Node 1: supervisor_node<br/>Pops CSV batch or runs autonomous zero-CSV discovery"]
    B --> C["Node 2: parallel_workers_node<br/>Homepage scrape + <30d signals + buyer/SMTP verification"]
    C --> D["Node 3: adversarial_verifier_node<br/>Cross-family critic: ICP, <30d verbatim quote+URL, SMTP email, <=65w copy"]
    D -->|"target_count not met & budget/iterations remain"| B
    D -->|"target_count, max_iterations, or max_cost_usd reached"| E["Saved in v2_prospects / streamed via SSE"]
```

- **Node 0 (`client_brain_node`)**: Scrapes `client_url`, runs search context, and persists a `ClientBrainSpec` (`company_name`, `required_tech_or_connectors`, `target_icp`, `hard_disqualifiers`, `buyer_titles`, `discovery_queries`) in `v2_missions`.
- **Node 1 (`supervisor_node`)**: Dispatches unseen `uploaded_domains` in batches (`5` in `demo_3`, `8` in `pilot_30`) or discovers new B2B root domains autonomously when no CSV domains remain.
- **Node 2 (`parallel_workers_node`)**: Runs concurrent domain scouts using free homepage scrapes, `<30d` live signal search (`Perplexity Search` → `Tavily` 30d + `Serper` `qdr:m` → Mesh `perplexity/sonar-pro-search`), and `BuyerVerificationClient` (Apollo → Serper LinkedIn + site context → GetProspect → live SMTP RCPT + catch-all probe).
- **Node 3 (`adversarial_verifier_node`)**: Enforces deterministic `<30d` verbatim signal/ATS checks (blocking stale URLs, `/case-study` & `/clients` pages, and ungrounded URLs), SMTP-verified buyer email, adversarial ICP audit, and solo-founder copy rules (`<=65` words email body, `<=295` chars LinkedIn note, singular `"I"` never `"we"/"our"/"us"`, zero links/pricing/placeholders/em dashes/`!`) with 1 automatic repair retry before rejecting (`ICP_MISMATCH`, `STALE_OR_MISSING_SIGNAL`, `UNVERIFIED_BUYER`, `COPY_NONCOMPLIANT`).
- **Loop (`route_after_verification`)**: Scouts replacements until `target_count` (`demo_3`: 3, `pilot_30`: 30), `max_iterations`, or `max_cost_usd` is hit.

---

## Tech Stack & Project Structure

- **Backend**: Python, FastAPI (`2.0.0`), `langgraph`, `httpx`, `beautifulsoup4`, `openai` SDK (pointed at Mesh API), `dnspython`, `smtplib` (SMTP RCPT probing & sending), SSE streaming, `python-docx` (exports), SQLite (WAL mode + thread write lock).
- **Frontend**: Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS v4, `lucide-react`.

```text
ai-sdr-employee/
├── backend/
│   ├── main.py            # FastAPI routes (v1 + mounted /api/v2 router), CORS, lifespan DB init
│   ├── langgraph_v2.py    # Non-linear LangGraph multi-agent v2 engine & standalone app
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
│   └── src/app/page.tsx   # Control dashboard UI (currently wired to v1 endpoints)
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
    ├── test_funnel.py
    └── test_langgraph_v2.py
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
| `GET` | `/api/missions/{id}/export-csv` | Export CSV (`scope=all\|approved\|client`, optional `include_rejected=false` for `client`) |
| `GET` | `/api/missions/{id}/export-doc` | Export formatted `.docx` Lead Intelligence Playbook (`include_rejected=true` by default) |
| `GET` | `/api/ledger` | View all `SENT` and `DNC` records |
| `GET` | `/api/ledger/export-csv` | Download `SENT`/`DNC` ledger as CSV |
| `POST` | `/api/send-email` | Send email via SMTP and mark prospect `SENT` |
| `POST` | `/api/triage-reply` | Classify a pasted reply and draft response |
| `GET` | `/api/inbox/sync` | Fetch unread IMAP emails and run `ReplyTriageAgent` on each |
| `POST` | `/api/v2/missions/demo-stream` | SSE stream of LangGraph v2 progress and verified P1 lead cards |
| `POST` | `/api/v2/missions/run` | Run LangGraph v2 mission synchronously and return verified/rejected leads + USD cost |
| `GET` | `/api/v2/missions/{mission_id}` | Fetch v2 mission details, `client_brain`, prospects, usage logs, and total USD cost |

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

# Optional v2 LangGraph model routing & <30d search
MODEL_ORCHESTRATOR=anthropic/claude-sonnet-5.5
MODEL_WORKER=google/gemini-2.5-flash
MODEL_WORKER_FALLBACK=openai/gpt-4o-mini
MODEL_VERIFIER=anthropic/claude-sonnet-5.5
MODEL_SEARCH_LLM=perplexity/sonar-pro-search
PERPLEXITY_API_KEY=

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

API docs available at `http://localhost:8000/docs`. To run the v2 LangGraph engine standalone instead of via the mounted `/api/v2` router:

```bash
uvicorn backend.langgraph_v2:app --port 8000 --reload
```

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

Covers Stage 0 filtering, CSV schema detection, prompt injection fencing, URL/verbatim evidence gates, case-study misattribution rejection, competitor gating, copy compliance, CSV/DOCX exports, and the v2 LangGraph engine (`v2_*` DB coexistence, `<30d` deterministic signal & ATS verification, solo-founder copy rules, SMTP/catch-all blocking, non-linear replacement loop, and mounted `/api/v2/missions/{mission_id}`).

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
