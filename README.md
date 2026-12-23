# OutboundOS

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite WAL](https://img.shields.io/badge/Storage-SQLite_WAL-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://www.sqlite.org/wal.html)
[![Docker Ready](https://img.shields.io/badge/Docker-ARM64_%2F_x86__64-2496ED?style=flat-square&logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

**Self-hosted multi-inbox outbound email, P2P warmup, deliverability verification, and autonomous reply-handling engine.**

Built with Python, FastAPI, asyncio, and SQLite (WAL mode) to replace multi-tool SaaS outbound & warmup stacks on your own workstation or `$0–$5/mo` Linux VPS (`ARM64` / `x86_64`). Supports multi-campaign inbox isolation (`general_b2b`, `job_search`, `missed_call_restoration`) across Google Workspace/Gmail, Outlook/M365, Namecheap PrivateEmail, Zoho, or custom SMTP/IMAP, backed by automatic multi-provider LLM failover (Groq, Gemini, OpenAI, Anthropic, Zhipu GLM, OpenRouter, or local Ollama).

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

- **Multi-Campaign Profile & Pool Isolation (`core/campaign_profile.py`, `core/targeting_chat.py`, `core/account_pool.py`):**
  - Resolves per-campaign mode, sender persona, allowed touch count, and scoped account tags (`allowed_account_ids`, `account_tag`, `strict_inbox_isolation`), keeping agencies, custom B2B offers, and job/internship campaigns isolated across separate inboxes, copywriters, and timezones without cross-campaign bleed.
  - Scales daily capacity linearly with fleet size using Health-Gated active-day ramps (28-day new, 14-day aged, 0-day flat), mandatory 12h new-inbox soak, rolling 7-day bounce/block `HealthGate` throttling (50% cut or 24h `warmup_only` rest), and automatic credential lockout detection (`auth_required`).
- **RFC 3464 Bounce Telemetry, Reputation Shield & Pre-Send Guards (`core/imap_poller.py`, `core/delivery_recovery.py`, `core/sequence_manager.py`):**
  - Parses `X-Failed-Recipients`, `message/delivery-status`, `message/rfc822`, and raw SMTP diagnostic codes (`4xx`/`5xx`/`69585`) from MIME DSN reports to classify `domain_dead` (`NXDOMAIN`), `soft_bounce_temp` (`451`/`552` OverQuota), `recipient_hard_bounce` (`550 5.1.1`), `recipient_policy_blocked` (`550 5.7.520` forwarding/Mimecast/Proofpoint/Barracuda blocks), and Gmail `69585` `sender_blocked` throttling.
  - Immediately suppresses recipient-policy blocks (`suppression_list`), enforces a strict lifetime block cap (max 2 blocks across the entire lead before permanent quarantine), restricts hard-bounce rescue (`rescue_bounced_leads_batch`) to SMTP-`verified` addresses, and filters suppressed, previously bounced, or repeatedly blocked leads in pre-send Touch 1 and cadence SQL queries.
- **Verification Pipeline & Scraping Hygiene (`core/hunter_engine.py`, `core/nominative_enricher.py`, `core/lead_replenisher.py`):**
  - Performs DNS `MX` + RFC 7505 Null MX (`.`), `SPF`/`DMARC` TXT checks, catch-all detection, and `first.last@domain` SMTP `RCPT TO` probes, falling back cleanly with conservative `likely_valid` / `risky_unverified` caps when outbound Port 25 is firewalled (`has_spf`/`has_dmarc` required for unprobed domains).
  - Filters doorway slugs, national franchises, blog/aggregator pages, automated role mailboxes (`alert@`, `schedule@`, `tickets@`, `zendesk@`), `%`-encoded addresses, and relative SERP redirects (`/go/v1/`, `/RU=`), while isolating per-host async crawls (`11s`).
- **Non-Blocking Scheduler & Adaptive Wave Pacing (`core/auto_scheduler.py`, `core/sequence_manager.py`, `core/timezone_helper.py`):**
  - Dispatches parallel staggered waves across active inboxes aligned with prospect local peak reply windows (`learned` + industry heuristics) while automatically shifting cooldown spacing (`240s–420s`) by remaining quota and time-to-close so daily volume finishes ahead of Pacific midnight or machine sleep.
  - Offloads lead replenishment to non-blocking background asyncio tasks (`_replenish_task`) once minimum lead buffer is met so scraping never stalls active dispatch waves, anchors retry timers to wall-clock time, runs boot/sleep catch-up recovery, and performs 12h `PRAGMA wal_checkpoint(TRUNCATE)` with rolling 5-day SQLite backups.
- **Deterministic Reply Shields, Human Handoff & `[Gmail]/Sent Mail` Sync (`core/reply_agent.py`, `core/imap_poller.py`, `core/human_followup_tracker.py`, `core/reactivation_agent.py`):**
  - Applies deterministic pre-LLM guards for explicit opt-outs (`UNSUBSCRIBE`), helpdesk auto-ticket receipts (Zendesk/Freshdesk/HelpScout/Intercom `AUTO_TICKET_ACK`), Out-of-Office travel auto-responders (`OUT_OF_OFFICE`), wrong-person notices, and post-close courtesies before invoking LLM classification.
  - Syncs manual replies sent directly from Gmail (`HUMAN_GMAIL_SENT`), locks `human_handoff = 1` cleanly, resets `human_followup_count` and alert dedup keys on fresh multi-turn `HUMAN_HANDOFF_INBOUND` replies, dispatches 5 spaced Telegram reminders (`48h -> 72h -> 96h -> 120h -> 144h`, quiet-hour gated), matches Calendly confirmations in IMAP + webhooks, and archives silent post-reactivation (`step=98`) threads after 7 days.
- **Multi-Provider LLM Router & Alert Deduplication (`core/llm_client.py`, `core/notifier.py`, `core/crm_engine.py`):**
  - Routes across GLM, Groq, OpenRouter, Gemini, OpenAI, Anthropic, and Ollama with `json_mode` fallback, automatic cooldown caching on Groq TPD/RPD `429` limits and `404` model errors, and key-/window-scoped Telegram alert deduplication (`dedup_key`, `dedup_hours`).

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
│   ├── campaign_profile.py         # Multi-campaign mode, persona & inbox scope resolver
│   ├── planner.py                  # GTM campaign strategy & copy planner
│   ├── targeting_chat.py           # Conversational ICP strategist
│   ├── llm_client.py               # Multi-provider LLM client with 429/404 failover cache
│   ├── orchestrator.py             # High-level campaign coordinator
│   ├── domain_onboarder.py         # Bulk domain importer, warmup math & .env helper
│   ├── nominative_enricher.py      # Corporate email permutation & SMTP RCPT probing
│   ├── hunter_engine.py            # DNS MX/SPF/DMARC checks & deliverability scoring
│   ├── human_lead_finder.py        # Site contact extraction & decision-maker ranking
│   ├── crm_engine.py               # Deal pipeline, thread drawer & Hunter queue bridge
│   ├── account_pool.py             # Inbox rotation, 14d/28d ramp & HealthGate
│   ├── auto_scheduler.py           # Non-blocking cycle runner, boot catch-up & WAL backups
│   ├── safe_mailer.py              # Paced SMTP dispatcher & suppression enforcement
│   ├── delivery_recovery.py        # Failure classifier, lifetime block cap & bounce rescue
│   ├── imap_poller.py              # IMAP listener, DSN bounce, Calendly & Sent Mail sync
│   ├── peer_warmup_engine.py       # P2P warmup generator & spam/star sweeper
│   ├── reply_agent.py              # Pre-LLM guards, intent classification & AE closer
│   ├── prospect_actions.py         # Safe prospect-facing micro-actions & asset delivery
│   ├── human_followup_tracker.py   # 5-touch spaced Telegram reminders for manual handoffs
│   ├── ae_deal_room.py             # Objection playbooks & pre-call deal briefs
│   ├── sales_qa_gate.py            # Pre-send 0-100 copy & hallucination QA gate
│   ├── revops_intel.py             # Funnel telemetry & step attribution engine
│   ├── sequence_manager.py         # 5-touch cadence & adaptive JIT wave dispatcher
│   ├── reactivation_agent.py       # Stalled lead reactivation & 7d archival engine
│   ├── lead_replenisher.py         # Multi-source discovery, filtering & buffer management
│   ├── timezone_helper.py          # Regional & industry send-window enforcement
│   ├── feedback_loop.py            # Campaign reply/bounce optimization analysis
│   ├── power_manager.py            # Windows stay-awake guard (no-op on Linux)
│   ├── clean_copywriter.py         # Adaptive plain-text email generator
│   └── notifier.py                 # Telegram (key-deduped), Discord, ntfy.sh & email alerts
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

MIT License — if you find OutboundOS useful for your outbound infrastructure, consider giving it a ⭐ to follow upcoming releases!
