# OutboundOS

**Self-hosted multi-inbox outbound email, peer warmup, verification, and autonomous reply-handling system.**

Built with Python, FastAPI, asyncio, and SQLite (WAL mode). Connect multiple sender accounts across Google Workspace/Gmail, Outlook/M365, Namecheap PrivateEmail, Zoho, or custom SMTP/IMAP; configure one or more LLM providers (Groq, Gemini, OpenAI, Anthropic, Zhipu GLM, OpenRouter, or local Ollama); define your ICP in `/chat`; and run continuously on a local workstation or Linux VPS (ARM64 / x86_64).

---

## Workspace Overview

![OutboundOS Live Walkthrough](static/screenshots/outboundos-demo.gif)

| Targeting Strategist (`/chat`) | Bulk Inbox Onboarding & Warmup Ramp |
|---|---|
| ![OutboundOS Targeting Chat](static/screenshots/chat-workspace.png) | ![Bulk Domain Onboarding](static/screenshots/connect-domains.png) |

---

## Quick Start

### 1. Install & Launch

**Windows (PowerShell):**
```powershell
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

**macOS / Linux:**
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

For a terminal-only workflow instead of the web server, run `python chat.py`.

### 2. Configure Providers, Sender Inboxes & Targeting
1. Open **`http://localhost:8000/chat`**.
2. Add one or more LLM API keys (**Groq**, **Gemini**, **OpenAI**, **Anthropic**, **OpenRouter**, **Zhipu GLM**, or **Ollama**). Configuring multiple providers enables automatic failover on rate limits or quota exhaustion.
3. Open **Connect Domains**, paste `email,password` or `email:password` entries (or upload CSV), pick a **28-Day**, **14-Day**, or **0-Day** ramp profile, and save.
4. Define your target customer profile and offer in chat to start lead discovery, MX/SMTP verification, peer warmup, and paced sequence execution.

### 3. Web Interfaces
- **Targeting Chat:** `http://localhost:8000/chat`
- **Mission Control Dashboard:** `http://localhost:8000`
- **Follow-Ups & Inbox Health:** `http://localhost:8000/followups`
- **CRM Pipeline & Domain Audit:** `http://localhost:8000/crm`

---

## Architecture

```mermaid
flowchart TD
    Chat["Targeting Workspace (/chat, chat.py)"] --> LeadGen["Lead Discovery & Enrichment (SERP, Hiring Intent, Social Bios, DNS/SMTP)"]
    LeadGen --> Pool["Multi-Inbox Pool & HealthGate (14d/28d Ramp, 24h Cooldowns)"]
    Pool --> Mailer["Paced SMTP Dispatcher (Round-Robin, Per-Inbox Cooldown & Jitter)"]
    Mailer --> Scheduler["Async Scheduler (Timezone Windows, Boot Catch-Up, WAL Checkpoints)"]
    Scheduler --> IMAP["IMAP Poller (2.5m Listen, DSN Bounces, Spam Rescue, Sent Mail Sync)"]
    IMAP --> Closer["Inbound Closer & Handoff (ReplyAgent, Calendly Sync, 5-Touch Human Reminders)"]
    Scheduler --> Warmup["P2P Warmup Engine (Auto-Read, Star, Replies for Warmup Accounts)"]
```

### Key Technical Capabilities

- **1-on-1 Human Handoff & `[Gmail]/Sent Mail` Sync (`core/human_followup_tracker.py`, `core/imap_poller.py`):**
  - Resolves cross-domain conversation threads using `In-Reply-To`/`References` headers and `processed_inbox_messages`, synchronizes manual replies sent directly inside Gmail (`HUMAN_GMAIL_SENT`), and updates `human_last_outbound_at` and `human_last_nudge_at`.
  - Sets `human_handoff = 1` on demo/walkthrough requests, `MEETING_READY`, `ASYNC_DEAL_READY`, and CRM locks to halt automated sequences and reactivation sweeps. Fires spaced reminders (`+48h -> +72h -> +96h -> +120h -> +144h`, quiet-hour gated, capped at 5), then switches permanently to reply-only alerts.
- **RFC 3464 Bounce Telemetry, SERP/Crawl Resilience & HealthGate (`core/imap_poller.py`, `core/delivery_recovery.py`, `core/lead_replenisher.py`, `core/hunter_engine.py`, `core/account_pool.py`):**
  - Parses `X-Failed-Recipients`, `message/delivery-status`, `message/rfc822`, and raw SMTP diagnostic codes (`451`/`550`/`552`/`69585`) from MIME bounce reports and separates sender-side reputation blocks (`sender_blocked`), temporary deferrals (`4xx`/`552` OverQuota), transient DNS timeouts, dead domains (`NXDOMAIN`), and genuine recipient hard bounces (`550 5.1.1`).
  - Protects innocent prospects on sender blocks by re-routing undone sends to healthy inboxes with fresh copy while tripping `HealthGate` warmup cooldowns on blocked sender accounts, and runs periodic website alternate-email rescue (`rescue_bounced_leads_batch`) for hard-bounced or full-mailbox leads on live domains.
  - Filters relative SERP redirects (`/go/v1/`), supports throttled Yahoo organic `/RU=` extraction alongside `DDGS`, isolates per-host `asyncio.wait_for` crawl timeouts (`11s`), blocks SEO doorway domains, and prevents unprobed role addresses from receiving false `verified` scores when outbound Port 25 is blocked.
  - Computes inbox bounce rates over `status IN ('sent', 'bounced')`, resets telemetry windows via `health_reset_at` on credential re-import, keeps `warmup_only` accounts in peer warmup rotation, holds follow-ups during 24h `warmup_only` rests to preserve thread integrity, and separates transient socket timeouts from credential lockouts.
- **Calendly Booking Sync & Reactivation Guard (`core/imap_poller.py`, `core/reactivation_agent.py`, `app.py`):**
  - Matches `notifications@calendly.com` and `calendar-notification@google.com` booking emails in IMAP (alongside HMAC-verified `POST /api/webhooks/calendly`), promotes matched leads to `meeting_booked`, cancels pending drafted touches, and excludes `meeting_booked` rows from reactivation sweeps.
- **LLM Resilience, Lock-Free DB Scheduling & CRM (`core/llm_client.py`, `core/reply_agent.py`, `core/auto_scheduler.py`, `core/crm_engine.py`):**
  - Passes structured `response_format` in `json_mode` (`max_tokens=2048` with clean fallback on `json_validate_failed`), respects Groq TPD retry headers, runs scheduler cycles outside blocking heartbeats, avoids holding SQLite locks across `asyncio.sleep` or network awaits, runs 12h `PRAGMA wal_checkpoint(TRUNCATE)` with rolling 5-day backups, and exposes `/crm` Kanban stages, thread replies, and DNS/SPF/DMARC diagnostics (`/api/hunter/verify-email`).

---

## Core Subsystems

| Subsystem | Module(s) | Responsibility |
|---|---|---|
| **Lead Discovery & Enrichment** | `core/lead_replenisher.py`, `core/nominative_enricher.py`, `scrapers/*` | Multi-metro SERP discovery, hiring signals, social bios, site crawling, and `first.last@domain` permutation + SMTP `RCPT TO` probes |
| **Deliverability & MX Shield** | `core/hunter_engine.py`, `core/safe_mailer.py`, `core/account_pool.py` | DNS MX / RFC 7505 Null MX checks, SPF/DMARC scoring, 14d/28d ramp schedules, HealthGate throttling, and per-inbox cooldown jitter |
| **P2P Warmup Engine** | `core/peer_warmup_engine.py`, `core/imap_poller.py` | Inter-pool thread generation, `[Gmail]/Spam` rescue, read/star signals, and warmup replies |
| **Inbound Closer & QA** | `core/reply_agent.py`, `core/sales_qa_gate.py`, `core/ae_deal_room.py` | Deterministic pre-LLM opt-out guard, intent classification, pre-send 0–100 copy QA gate, and pre-call deal briefs |
| **Cadence & Handoff** | `core/sequence_manager.py`, `core/reactivation_agent.py`, `core/human_followup_tracker.py` | 5-touch JIT follow-ups aligned with prospect business hours (`core/timezone_helper.py`), stalled-lead reactivation, and manual handoff reminders |
| **CRM & RevOps** | `core/crm_engine.py`, `core/revops_intel.py`, `core/feedback_loop.py` | Pipeline board (`/crm`), manual thread composer, step/funnel attribution (`/api/revops/executive-summary`), and copy feedback analysis |
| **Daemon & Notifications** | `core/auto_scheduler.py`, `run_daemon.pyw`, `core/notifier.py`, `core/power_manager.py` | Boot/sleep catch-up, WAL maintenance & DB backups, Telegram/Discord/ntfy/email push alerts, and Windows keep-alive |

---

## Linux VPS & Container Deployment

Tested for Ubuntu/Debian (`x86_64` and `ARM64` such as Oracle Cloud Ampere A1).

### Option 1: `systemd` Service
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
bash deploy/install_vps.sh
```

### Option 2: Docker Compose
```bash
cp .env.example .env
docker compose up -d --build
```

> **Ports:** Allow outbound TCP ports **`587`** (STARTTLS), **`465`** (SMTPS), and **`993`** (IMAPS). Restrict web UI port **`8000`** to localhost, VPN, or an authenticated reverse proxy.

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Project Structure

```
├── app.py                          # FastAPI server, UI routes, webhooks & REST APIs
├── chat.py                         # Interactive terminal targeting CLI
├── config.py                       # Pydantic environment configuration
├── database.py                     # SQLite schema, migrations & WAL connection helpers
├── run_daemon.pyw                  # Cross-platform daemon supervisor & PID/restart manager
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment configuration template
├── Dockerfile                      # Container image (ARM64 / x86_64)
├── docker-compose.yml              # Docker Compose service configuration
├── deploy/install_vps.sh           # Ubuntu/Debian systemd installer
├── templates/
│   ├── chat.html                   # Targeting chat UI, API key & domain onboarding modals
│   ├── dashboard.html              # Campaign overview dashboard
│   ├── followups.html              # Sequences, replies & inbox health monitor
│   └── crm.html                    # Pipeline board, lead drawer & Hunter domain inspector
├── core/
│   ├── targeting_chat.py           # Conversational ICP strategist
│   ├── llm_client.py               # Multi-provider LLM client with automatic failover
│   ├── orchestrator.py             # High-level campaign coordinator
│   ├── domain_onboarder.py         # Bulk domain importer, warmup math & .env helper
│   ├── nominative_enricher.py      # Corporate email permutation & SMTP RCPT probing
│   ├── hunter_engine.py            # DNS MX/SPF/DMARC checks & deliverability scoring
│   ├── crm_engine.py               # Deal pipeline, thread drawer & Hunter queue bridge
│   ├── account_pool.py             # Inbox rotation, 14d/28d ramp & HealthGate
│   ├── auto_scheduler.py           # Autonomous cycle runner, boot catch-up & WAL backups
│   ├── safe_mailer.py              # Paced SMTP dispatcher & suppression enforcement
│   ├── delivery_recovery.py        # Failure classifier, sender-block rerouting & bounce rescue
│   ├── imap_poller.py              # IMAP listener, DSN bounce, Calendly & Sent Mail sync
│   ├── peer_warmup_engine.py       # P2P warmup generator & spam/star sweeper
│   ├── reply_agent.py              # Inbound classification, opt-out guard & AE closer
│   ├── human_followup_tracker.py   # 5-touch spaced Telegram reminders for manual handoffs
│   ├── ae_deal_room.py             # Objection playbooks & pre-call deal briefs
│   ├── sales_qa_gate.py            # Pre-send 0-100 copy & hallucination QA gate
│   ├── revops_intel.py             # Funnel telemetry & step attribution engine
│   ├── sequence_manager.py         # 5-touch cadence & JIT follow-up dispatcher
│   ├── reactivation_agent.py       # Stalled lead reactivation engine
│   ├── lead_replenisher.py         # Multi-source discovery, filtering & buffer management
│   ├── timezone_helper.py          # Regional & industry send-window enforcement
│   ├── feedback_loop.py            # Campaign reply/bounce optimization analysis
│   ├── power_manager.py            # Windows stay-awake guard (no-op on Linux)
│   ├── clean_copywriter.py         # Adaptive plain-text email generator
│   └── notifier.py                 # Telegram, Discord, ntfy.sh & email alerts
├── scrapers/
│   ├── lead_discovery.py           # Web SERP & OpenStreetMap lead discovery
│   ├── intent_hunter.py            # Hiring-intent job board scraper
│   ├── buying_signal_hunter.py     # Intent/buying-signal prospect discovery
│   ├── crawl_engine.py             # Bounded async site crawler
│   ├── social_bio_hunter.py        # Public social bio email/domain extractor
│   └── social_reach.py             # Social presence enrichment helpers
├── auditor/
│   └── pain_point_engine.py        # Site diagnostic pain-point analyzer
├── generator/
│   ├── copywriter.py               # Sequence copy generator
│   ├── dossier_builder.py          # Pre-call dossier synthesizer
│   └── funnel_builder.py           # Dynamic HTML audit landing page builder
└── tests/
    └── test_core_suite.py          # Core unit test suite
```

---

## License

MIT License
