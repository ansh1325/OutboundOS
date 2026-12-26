# OutboundOS

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite WAL](https://img.shields.io/badge/Storage-SQLite_WAL-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://www.sqlite.org/wal.html)
[![Test Suite](https://img.shields.io/badge/Tests-54_Passing-2EA44F?style=flat-square)](#-testing--verification)
[![Docker Ready](https://img.shields.io/badge/Docker-ARM64_%2F_x86__64-2496ED?style=flat-square&logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

**Self-hosted autonomous GTM, buyer-intent discovery, deliverability defense, and AI reply-closing infrastructure.**

OutboundOS is a production outbound revenue engine built with Python (`FastAPI`, `asyncio`, `httpx`, `dnspython`, `Playwright`, `Crawl4AI`, stdlib `smtplib`/`imaplib`, and `SQLite` in WAL mode). It runs unattended on a desktop workstation or a `$0–$5/mo` Linux VPS (`x86_64` / `ARM64`), isolates multiple campaign verticals (`missed_call_restoration`, `general_b2b`, `job_search`), scales daily sending capacity linearly across 20+ Google/Gmail, Outlook/M365, Zoho, or PrivateEmail inboxes, enforces multi-layer pre-send buyer and bounce shields, and conducts multi-turn prospect conversations autonomously until a meeting request or commercial/billing trigger locks handoff to a human.

---

## Core Architectural Invariants

Before inspecting individual modules, four non-negotiable system guarantees govern every runtime loop:

1. **Strict Human-Handoff Isolation (`human_handoff = 1`):** Once a lead explicitly asks for a call/meeting or raises money, invoice, payment, or contract questions (`is_money_or_purchase_inquiry()`), automated cold follow-ups, reactivation nudges, and AI replies are blocked at both the database query layer and inside `SafeMailer` (`safe_mailer.py`) and `AutonomousReactivationAgent` (`reactivation_agent.py`).
2. **Defense-in-Depth Bounce & Reputation Protection:** Prospects pass DNS MX / Null MX (RFC 7505) checks, catch-all and role-address buyer gates, `SalesQAGate` hallucination/copy grading, permanent `suppression_list` verification, and live pre-flight DNS MX resolution before touching an SMTP socket. Account health blocks trigger automatic 24h–72h quarantines and inbox rerouting without falsely suppressing healthy prospects.
3. **Zero Wasted Post-Graduation Warmup Quota:** Inboxes auto-graduate from outbound P2P warmup once their configured ramp window finishes (`Day > 14` for aged mode `2`, `Day > 28` for fresh mode `1`), and `cold + warmup < effective_limit` guarantees full daily capacity flows to real prospects while still rescuing peer threads in spam.
4. **Full-Fleet Linear Throughput with Sleep/Reboot Resilience:** Dynamic cooldowns (`_compute_adaptive_cooldown_seconds`) compress proportionally across active accounts to finish daily volume within a `<= 150`-minute sending window, while 1-day boot bursts and midnight-shift catch-ups recover missed desktop downtime automatically.

---

## Table of Contents

- [Workspace Overview](#-workspace-overview)
- [System Architecture](#-system-architecture)
- [Quick Start](#-quick-start)
- [Engineering Deep Dive](#-engineering-deep-dive)
  - [1. Multi-Campaign Isolation & Profile Resolution](#1-multi-campaign-isolation--profile-resolution)
  - [2. Buyer-Intent Discovery, DP Name Normalization & Own-Apollo Waterfall](#2-buyer-intent-discovery-dp-name-normalization--own-apollo-waterfall)
  - [3. Deliverability Shields, Warmup Graduation & 72h HealthGate](#3-deliverability-shields-warmup-graduation--72h-healthgate)
  - [4. Adaptive <=150m Pacing, Boot Recovery & WAL Maintenance](#4-adaptive-150m-pacing-boot-recovery--wal-maintenance)
  - [5. Grounded 1-of-1 Copy, SalesQAGate & SecondBrainOS](#5-grounded-1-of-1-copy-salesqagate--secondbrainos)
  - [6. 90s IMAP Poller, Multi-Turn Trial Closer & Human Handoff](#6-90s-imap-poller-multi-turn-trial-closer--human-handoff)
  - [7. Lookalike Twins, Multichannel DMs & 60-Day Client Checkpoint](#7-lookalike-twins-multichannel-dms--60-day-client-checkpoint)
  - [8. Priority-Gated 10-Provider LLM Failover Router](#8-priority-gated-10-provider-llm-failover-router)
- [Control Plane: Personal Dot (`/dot` & Telegram)](#-control-plane-personal-dot-dot--telegram)
- [Web UI & REST API Surface](#-web-ui--rest-api-surface)
- [Configuration](#-configuration)
- [Linux VPS & Container Deployment](#-linux-vps--container-deployment)
- [Testing & Verification](#-testing--verification)
- [Repository Layout](#-repository-layout)
- [Contributing & License](#-contributing--license)

---

## Workspace Overview

![OutboundOS Live Walkthrough](static/screenshots/outboundos-demo.gif)

| Targeting Strategist (`/chat`) | Bulk Inbox Onboarding & Warmup Ramp |
|---|---|
| ![OutboundOS Targeting Chat](static/screenshots/chat-workspace.png) | ![Bulk Domain Onboarding](static/screenshots/connect-domains.png) |

### Web Interfaces (`templates/` & `app.py`)

| Route | Purpose |
|---|---|
| `/` | Mission Control dashboard: live fleet quota, active campaign switcher, pipeline telemetry, and recent send log |
| `/chat` | Interactive Targeting Strategist UI, multi-provider LLM setup, and bulk inbox text/CSV onboarding |
| `/dot` | Browser mirror of Personal Dot (`/status`, `/accounts`, `/catchup`, inline approvals, background goals, memory) |
| `/followups` | 4-touch cadence monitor, inbound reply classifications, bounce/block recovery telemetry, and account health |
| `/crm` | Kanban/table deal pipeline, thread viewer, manual reply composer, `human_handoff` locks, and Hunter domain inspector |
| `/activate/{slug}` | Branded client self-activation page wired to Stripe checkout links and post-payment onboarding |
| `/audit/{slug}` | Dynamic per-lead HTML audit funnels served from `funnels` with visit tracking |

---

## System Architecture

```mermaid
flowchart TD
    Ctrl["Control Plane (/chat, /dot, /crm, chat.py, Telegram Dot)"] --> Prof["Profile & Pool Resolver (campaign_profile.py)"]
    Prof --> Disc["Buyer Discovery (BuyingSignal, IntentHunter, SocialBios, Maps, BBB, OSM, Apollo)"]
    Disc --> Gate["Pre-Queue Buyer & Verification Gates (lead_replenisher.py, hunter_engine.py, nominative_enricher.py)"]
    Gate --> Copy["1-of-1 Copywriter & SalesQAGate (clean_copywriter.py, sales_qa_gate.py)"]
    Copy --> Seq["Adaptive Sequence Dispatcher (sequence_manager.py, timezone_helper.py)"]
    Seq --> Pool["Inbox Pool & HealthGate (account_pool.py: 28d/14d/0d ramp, 72h repeat-block quarantine)"]
    Pool --> Mail["SafeMailer (safe_mailer.py: Pre-flight MX, human_handoff block, SuppressionGuard)"]
    Sched["AutoScheduler (auto_scheduler.py: <=150m waves, scaled buffer, 12h WAL checkpoint, 60d checkpoint)"] --> Seq
    Sched --> Warm["P2P Warmup Engine (peer_warmup_engine.py: auto-graduation, Day 1-7 priority, spam rescue)"]
    Sched --> Imap["90s IMAP Poller (imap_poller.py: quoted Spam/Junk sync, DSNs, Calendly, Sent Mail sync)"]
    Imap --> Reply["Autonomous Closer & Handoff (reply_agent.py, human_followup_tracker.py, ae_deal_room.py)"]
    Imap --> Rec["Delivery Recovery & Bounce Rescue (delivery_recovery.py)"]
    Reply --> Brain["SecondBrainOS & LookalikeEngine (feedback_loop.py, lookalike_engine.py, revops_intel.py)"]
    Brain --> Copy
```

---

## Quick Start

### 1. Local Installation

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
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

> **Playwright Browser Binary (Optional):** For JS-rendered websites and Chromium discovery extraction, install Chromium once: `.venv\Scripts\python.exe -m playwright install chromium` (or `.venv/bin/python -m playwright install chromium`).

### 2. Persistent Windows Background Daemon

For hands-off operation across reboots, lid sleeps, and login sessions:

- **One-click start / restart:** run `restart_agent.bat` (gracefully stops any active instance via `run_daemon.pyw --stop`, clears `logs/agent_stopped.flag` and lockfiles, launches `run_daemon.pyw --start` via Task Scheduler or `pythonw.exe`, waits for HTTP `200` on `/api/scheduler/status`, and opens `/followups` unless `GTM_NO_BROWSER=1`).
- **Silent startup:** `start_gtm_agent.bat` invokes `run_daemon.pyw`; the supervisor rotates `logs/agent_daemon.log` past `5 MB`, acquires a startup race lock, keeps system network/CPU awake (`core/power_manager.py`), and supports `--stop`, `--start`, `--resume`, and `--foreground`.
- **Headless terminal strategist:** `python chat.py`.

### 3. First-Time Configuration
1. Open `http://localhost:8000/chat` and save one or more LLM API keys (**Groq**, **Gemini**, **NVIDIA NIM**, **Cerebras**, **SambaNova**, **Mistral**, **OpenRouter**, **Zhipu GLM**, **OpenAI**, **Anthropic**, or local **Ollama**).
2. Click **Connect Domains** (or `POST /api/accounts/bulk-import-text`), paste `email,password` / `email:password` lines or CSV, and pick a ramp mode: **28-Day** (`is_warmup_enabled=1`), **14-Day Aged** (`is_warmup_enabled=2`), or **0-Day Pre-Warmed** (`is_warmup_enabled=0`).
3. Launch a campaign from chat (or `POST /api/launch-campaign`) to generate strategy profiles, populate verified leads, warm inboxes, and begin paced multi-touch outreach.

---

## Engineering Deep Dive

### 1. Multi-Campaign Isolation & Profile Resolution

`core/campaign_profile.py` resolves every campaign into an isolated profile (`missed_call_restoration`, `general_b2b`, or `job_search`) via `resolve_campaign_profile()`:

- **Pool Scoping:** `_filter_accounts_for_pool()` in `core/account_pool.py` honors `allowed_account_ids`, `account_tag`, and `strict_inbox_isolation`, keeping personal `career`-tagged mailboxes separate from general outreach domains.
- **Mode-Isolated Prompts, Memory & Timing:** `SecondBrainOS` (`feedback_loop.py`) isolates `second_brain_memory` per `campaign_mode` so trade language never leaks into B2B/SaaS or engineering outreach, and `timezone_helper.py` enforces custom audience windows and weekend policies independently per campaign.

### 2. Buyer-Intent Discovery, DP Name Normalization & Own-Apollo Waterfall

Discovery (`core/lead_replenisher.py`, `scrapers/*`) prioritizes buying pain and live local businesses ahead of generic SERP scraping:

- **Signal-First Sources:** Chains `BuyingSignalHunter`, `IntentHunter` (active hiring for `dispatcher`, `intake coordinator`, `receptionist`, `CSR`, `SDR`, `account executive`), `SocialBioHunter` (30–90d LinkedIn, X/Twitter, GitHub, Hacker News, and Google News signals), Playwright Google Maps extraction, BBB lookups, OpenStreetMap Overpass/Nominatim queries (`countrycodes=us` for US campaigns), and optional Apollo API searches.
- **Site Intelligence & Off-Niche Shield:** `_extract_rich_company_intel()`, `_inspect_site_conversion_signals()`, and `_is_relevant_trade_site()` extract structured JSON (`services`, `office_hours`, `ownership_note`, `intake_gap`, `website_facts`) while filtering aggregators, consumer hardware/e-commerce brands, municipal water-outage trackers (`trackoutages.com`), third-party claims-billing vendors, city-state generic SEO titles (`Seattle, WA Plumber`), and enterprise sites (`Fortune 500`, `NYSE:`, `NASDAQ:`).
- **Boundary-Safe DP Slug Segmentation:** `_segment_concatenated_slug()` uses dynamic programming with positional boundary constraints on short connectors and 2-letter US state tokens so unspaced domain slugs humanize cleanly (e.g., `vaughnsepticsolution` -> `Vaughn Septic Solution`, `dayandnightplumbingsolutions` -> `Day & Night Plumbing Solutions`) instead of slicing surnames on state prefixes.
- **Zero-Cost "Own-Apollo" Enrichment (`core/apollo_engine.py`, `core/nominative_enricher.py`):** Rescues JS-heavy or `403`-protected sites with headless Chromium, extracts `Organization`/`Person` JSON-LD metadata, generates corporate name permutations tested over SMTP `RCPT TO` (with automatic Port `25` block detection), and optionally integrates `APOLLO_API_KEY`, `HUNTER_API_KEY`, and `ANYMAILFINDER_API_KEY`.

### 3. Deliverability Shields, Warmup Graduation & 72h HealthGate

Every outbound message passes deterministic reputation gates:

- **DNS & Verification Matrix (`core/hunter_engine.py`):** `inspect_domain_dns()` checks MX records, RFC 7505 Null MX (`.`), parked MX targets, SPF, and DMARC. `verify_email_sync()` separates `verified` (`250 OK`), `likely_valid`, `risky_catch_all`, `risky_unverified`, `mx_only`, and `invalid`. Non-verified catch-alls and role addresses at gated organizations are rejected by `qualify_buyer_lead()` and `evaluate_buyer_yes_no()`.
- **Pre-Flight Socket Guards (`core/sequence_manager.py`, `core/safe_mailer.py`):** `_passes_touch1_presend_shield()` blocks degraded legacy drafts right before queueing, while `safe_mailer.send_plain_email()` enforces the Emergency Kill Switch, permanent `suppression_list`, `human_handoff = 1` isolation, 3-minute per-recipient rapid-fire locks, and live `verify_mx_detailed()` resolution (treating transient DNS timeouts safely as retries rather than false hard bounces).
- **Ramp Schedules & Warmup Auto-Graduation (`core/account_pool.py`, `core/peer_warmup_engine.py`):**
  - **28-Day Ramp (`mode=1`):** `[Days 1–7: 0 cold/day warmup-only, 8–14: 12, 15–21: 22, 22+: 30–35]`.
  - **14-Day Aged Ramp (`mode=2`):** `[Days 1–3: 10, 4–7: 20, 8–10: 26, 11+: 30–35]`.
  - **12h Initial Soak:** New inboxes hold all cold outreach for their first 12 hours (`is_in_soak_period()`).
  - **Graduation Guard:** `is_warmup_graduated()` removes matured inboxes from initiating P2P warmup rounds, `can_send_warmup_reply()` caps `cold + warmup < effective_limit`, and `sweep_and_heal_warmup_threads()` rescues peer messages from `[Gmail]/Spam` and prioritizes unreplied Day `1–7` senders.
- **HealthGate & RFC 3464 Recovery (`core/account_pool.py`, `core/delivery_recovery.py`):** Evaluates post-reset and rolling 7-day block counts (`blocks_7d_rolling`). Warning thresholds halve daily volume; critical failures isolate the account into `warmup_only` for 24h (or **72h** on repeat Google `69585` blocks with `>= 4` rolling 7d blocks), resuming later at 50% capacity while `get_next_available_account()` ranks `healthy` inboxes ahead of `degraded` ones. RFC 3464 DSN classification separates `soft_bounce_temp` (`451`/`552`), `sender_quota_limit` (`5.4.5`), `domain_dead` (`NXDOMAIN`), `recipient_hard_bounce` (`550 5.1.1`), `recipient_policy_blocked` (`550 5.7.520` / Proofpoint / Mimecast / Barracuda / `5.2.2`), and Gmail `69585` `sender_blocked`.

### 4. Adaptive `<=150m` Pacing, Boot Recovery & WAL Maintenance

- **Wave & Cooldown Controller (`core/sequence_manager.py`):** `compute_effective_cooldown_seconds()` tunes per-inbox rest (`150–225s` standard pacing, compressing to `45–135s` on midday catch-ups) so the fleet drains daily quota within `<= 150` minutes without bursting any single inbox.
- **Boot & Rollover Burst (`_is_immediate_full_day_burst()`):** Immediately dispatches peak-scored queued outreach on startup when >= 20h elapsed since the last cold send (or >= 12h across a Pacific rollover).
- **Autonomous Daemon & DB Hygiene (`core/auto_scheduler.py`, `database.py`):** Triggers replenishment asynchronously when the lead reservoir dips below capacity-proportional thresholds (`min(pool_daily * 2, pool_daily + max(40, pool_daily // 4))`), performs 12-hour `PRAGMA wal_checkpoint(TRUNCATE)` maintenance with rolling 5-day backups under `data/backups/`, re-verifies `auth_required` accounts every 4h, and uses non-destructive schema upserts (`ON CONFLICT(...) DO UPDATE`).

### 5. Grounded 1-of-1 Copy, `SalesQAGate` & `SecondBrainOS`

- **Grounded Personalization (`core/clean_copywriter.py`):** Produces natural `70–105` word Touch 1 emails grounded in verified site observations (`company_intel`), strips duplicated comma-split greetings (`_strip_leading_greeting()`), and avoids canned mail-merge clichés.
- **SalesQAGate & JIT Cadence (`core/sales_qa_gate.py`, `core/sequence_manager.py`):** Grades every Touch 1 and JIT Touch 2–4 draft via deterministic checks (`FAKE_EVENT_REGEX`, `PLACEHOLDER_PATTERN`, spam phrases, raw URLs, uninvited cold pricing, broken salutations) with an optional 1-shot LLM tighten + deterministic fallback regeneration if QA rejects a draft. Leads archive cleanly after 4 cold touches (`Day 1`, `Day 3`, `Day 7`, `Day 11`) without wasting a 5th touch.
- **Outcome Learning (`core/feedback_loop.py`):** Measures human replies per angle (ignoring OOO/auto-acks), retires `0`-reply angles, and feeds winning patterns back into per-mode prompts.

### 6. 90s IMAP Poller, Multi-Turn Trial Closer & Human Handoff

- **90-Second IMAP Listener (`core/auto_scheduler.py`, `core/imap_poller.py`):** Runs independently of SMTP cadence cooldowns, properly quotes non-ASCII/spaced folders (`[Gmail]/Spam`, `"Junk Email"`), prevents false positives on `"failure"` inside normal subjects, syncs manual Sent Mail (`HUMAN_GMAIL_SENT`), and records Calendly webhook/email bookings.
- **Pre-LLM Reply Shields (`core/reply_agent.py`):** Classifies `UNSUBSCRIBE`, `AUTO_TICKET_ACK`, `AUTO_FORM_ACK`, `OUT_OF_OFFICE`, `WRONG_PERSON`, and `POLITE_DECLINE` deterministically before LLM triage, while evaluating `is_money_or_purchase_inquiry()` up front so pricing/invoice/checkout replies are never hijacked by free-trial closing branches.
- **Autonomous Closing & Handoff Reminders (`core/prospect_actions.py`, `core/human_followup_tracker.py`, `core/ae_deal_room.py`):** Handles Q&A, walkthrough clips (`ATTACH_DEMO_VIDEO`), live preview builds, and free trials autonomously; locks `human_handoff = 1` on purchase/meeting triggers, alerts via Telegram with a pre-call `ae_deal_room` brief, and schedules up to 5 spaced manual reminders (`48h -> 72h -> 96h -> 120h -> 144h`). Silently stale leads get one clean breakup touch via `AutonomousReactivationAgent` before archiving to `completed_no_reply` at +7 days.

### 7. Lookalike Twins, Multichannel DMs & 60-Day Client Checkpoint

- **Lookalike Twins (`core/lookalike_engine.py`):** Extracts ICP traits from won/booked/hot deals and manual seeds (`/lookalike`, `POST /api/lookalikes`) to score matching prospects during discovery while screening out call-center-heavy incumbents.
- **Multichannel Queue (`core/multichannel_assist.py`):** `GET /api/multichannel` and `/multichannel` generate copy-ready LinkedIn connection notes (`<= 275` chars) and grounded DMs for leads with verified social URLs.
- **60-Day Checkpoint (`core/auto_scheduler.py`):** On/after `DEFAULT_CLIENT_CHECKPOINT_DATE` (`2027-02-25`), holds sending and sends an inline Yes/No Telegram checkpoint (`checkpoint:yes` / `checkpoint:no`) so an operator explicitly confirms continuation or cleanly triggers a persistent shutdown.

### 8. Priority-Gated 10-Provider LLM Failover Router

`core/llm_client.py` rotates seamlessly across **10 cloud providers + local Ollama**, tracking per-slot quota headers and cooldowns:

| Order | Provider | Default / Active Fallback Models | Key Technical Behavior |
|---|---|---|---|
| 1 | **Zhipu GLM** | `glm-4-flash` | OpenAI-compatible JSON endpoint |
| 2 | **Groq** | `openai/gpt-oss-120b` -> `qwen/qwen3.8-27b` -> `openai/gpt-oss-20b` | Round-robin `GROQ_API_KEY` + `GROQ_API_KEYS`; reserves final RPD/TPD capacity for `priority="high"` reply triage |
| 3 | **Cerebras** | `gpt-oss-120b` | Ultra-fast OpenAI-compatible inference |
| 4 | **Google Gemini** | `gemini-2.5-flash` -> `gemini-3-flash-preview` -> `gemini-3.1-flash-lite-preview` -> `gemini-flash-latest` -> `gemini-flash-lite-latest` -> `gemma-4-31b-it` | Native JSON schema mode for Gemini models; text-mode fallback on Gemma |
| 5 | **NVIDIA NIM** | `nvidia/nemotron-3.5-super-vl-120b-a12b` -> `nvidia/nemotron-3.5-lightning-30b-a3b` -> `qwen/qwen4-35b-a3b` -> `poolside/laguna-xs-2.1` | Automatically skips retired `meta/llama-3.3-70b-instruct` (`410 Gone`), sets `enable_thinking: False` for fast JSON, strips `<think>` tags |
| 6 | **SambaNova** | `Meta-Llama-3.3-70B-Instruct` | Fast Llama fallback |
| 7 | **Mistral AI** | `mistral-small-latest` | European fallback tier |
| 8 | **OpenRouter** | `openrouter/free` | Multi-model free fallback |
| 9–10 | **OpenAI / Anthropic** | `gpt-4o-mini` / `claude-3-5-haiku-latest` | Commercial frontier fallback |
| 11 | **Local Ollama** | `>= 7B` local models (`llama3.3`, etc.) | `is_capable_local_model()` blocks `< 7B` models (`1b`/`3b`/`tiny`/`nano`/`mini`) from corrupting outbound emails |

---

## Control Plane: Personal Dot (`/dot` & Telegram)

Both Telegram (`TELEGRAM_BOT_TOKEN` + `ADMIN_TELEGRAM_CHAT_ID` / `TELEGRAM_CHAT_ID`) and `/dot` share the persistent `agent_goals`, `dot_memory`, and `dot_approvals` tables in `core/telegram_dot.py`:

| Command / Button | Description |
|---|---|
| `▶ Start Work` / `/startwork` | Clears holds/kill-switch, unlocks immediate burst, and completes 30+/day on every account (~150–180m) |
| `/menu` | Interactive inline control keyboard (`▶ Start Work`, Live Status, Accounts, Find 25 Leads, Wave, Replies, Goals, Pause/Resume, Poll) |
| `/status` | Live daily send counts, fleet quota, active account breakdown, lead buffer, and unread/pending deals |
| `/catchup` | Clears temporary cooldown holds to complete remaining daily capacity |
| `/find <n> in <loc>` | Launches asynchronous discovery, crawl, verification, and drafting in background task |
| `/accounts` / `/test_accounts` | Inspects fleet health and runs live SMTP auth diagnostics on blocked/`auth_required` mailboxes |
| `/wave` / `/warmup` / `/poll` | Executes immediate outreach wave, P2P warmup round, or full IMAP reply poll |
| `/replies` & `reply to <co> \| <msg>` | Lists active threads and stages outbound replies behind inline Telegram Yes/No confirmation |
| `/apollo`, `/linkedin`, `/x` | Own-Apollo enrichment status and 30–90d social prospect hunting |
| `/lookalike`, `/multichannel` | Adds lookalike company seeds or generates copy-ready social DMs |
| `/setplatform <name> <key>` | Persists runtime `serper`, `x`, `linkedin`, `apify`, `apollo`, or `hunter` credentials |
| `/pause`, `/resume`, `/goals` | Toggles the Emergency Kill Switch or manages background autonomous goals and rules |

> Alerts automatically silence noise from pre-warmup or unconfigured `auth_required` inboxes, and test runs isolate Telegram tokens in `tests/test_core_suite.py` so tests never spam your phone.

---

## Web UI & REST API Surface

Major endpoints in [app.py](app.py):

| Domain | Endpoints |
|---|---|
| **Scheduler & Safety** | `GET /api/scheduler/status`, `POST /api/scheduler/trigger`, `POST /api/warmup/trigger`, `GET\|POST /api/kill-switch`, `GET /api/suppression-list`, `GET /api/notifications` |
| **Chat & Setup** | `POST /api/chat/session`, `POST /api/chat/message`, `GET\|POST /api/setup/llm`, `GET /api/apollo/status`, `POST /api/setup/apollo` |
| **Fleet & DNS** | `GET /api/pool-stats`, `GET /api/accounts/warmup-math`, `GET /api/accounts/dns-health`, `POST /api/accounts`, `POST /api/accounts/bulk`, `POST /api/accounts/bulk-import-text`, `POST /api/accounts/{account_id}/resume`, `POST /api/accounts/{account_id}/tag`, `DELETE /api/accounts/{account_id}` |
| **Campaigns & Leads** | `POST /api/launch-campaign`, `GET /api/campaigns`, `POST /api/campaigns/{campaign_id}/status`, `GET /api/leads`, `GET /api/lead/{lead_id}`, `GET /api/lead/{lead_id}/sequence`, `POST /api/replenish-leads`, `POST /api/leads/import-csv`, `POST /api/copy/test-angles`, `POST /api/send-email`, `POST /api/run-cadence`, `POST /api/update-lead-status` |
| **CRM, Hunter & Social** | `GET /api/crm/prospects`, `GET /api/crm/pipeline`, `GET /api/crm/lead/{lead_id}`, `POST /api/crm/move-stage`, `POST /api/crm/lead/{lead_id}/note`, `POST /api/crm/lead/{lead_id}/enrich`, `POST /api/crm/lead/{lead_id}/custom-demo`, `POST /api/crm/lead/{lead_id}/reply-manual`, `POST /api/crm/lead/{lead_id}/human-handoff`, `POST /api/hunter/domain-search`, `POST /api/hunter/verify-email`, `POST /api/hunter/save-lead`, `GET\|POST /api/lookalikes`, `GET /api/multichannel` |
| **Replies, RevOps & Webhooks** | `POST /api/imap/poll`, `POST /api/handle-reply`, `GET /api/replies`, `GET /api/followups`, `GET /api/revops/executive-summary`, `GET /api/second-brain/telemetry`, `POST /api/second-brain/evolve`, `POST /api/optimize/{campaign_id}`, `GET /api/demo-video/check`, `POST /api/webhooks/stripe-onboard`, `POST /api/webhooks/calendly`, `GET\|POST /api/activate/{slug}` |
| **Personal Dot** | `GET /api/dot/status`, `POST /api/dot/command`, `POST /api/dot/callback`, `GET /api/dot/goals`, `GET /api/dot/memory` |

---

## Configuration

Copy `.env.example` to `.env`. Supported environment variables loaded by [config.py](config.py) and [core/llm_client.py](core/llm_client.py):

| Category | Variables | Notes |
|---|---|---|
| **Runtime & Storage** | `HOST`, `PORT`, `DEBUG`, `DATABASE_PATH`, `PUBLIC_BASE_URL` | Defaults to `0.0.0.0:8000` and `data/gtm_agent.db` (WAL) |
| **LLM Providers** | `DEFAULT_LLM_PROVIDER`, `ZHIPU_API_KEY` (`GLM_MODEL`), `GROQ_API_KEY` / `GROQ_API_KEYS` (`GROQ_MODEL`), `CEREBRAS_API_KEY` (`CEREBRAS_MODEL`), `GEMINI_API_KEY`, `NVIDIA_API_KEY` (`NVIDIA_MODEL`), `SAMBANOVA_API_KEY` (`SAMBANOVA_MODEL`), `MISTRAL_API_KEY` (`MISTRAL_MODEL`), `OPENROUTER_API_KEY` (`OPENROUTER_MODEL`), `OPENAI_API_KEY` (`OPENAI_MODEL`), `ANTHROPIC_API_KEY` (`ANTHROPIC_MODEL`), `OLLAMA_BASE_URL` (`OLLAMA_MODEL`) | Multiple configured keys trigger automatic `429`/`410`/`404` failover |
| **Sending & Conversion** | `DAILY_EMAIL_LIMIT`, `SEND_ON_SUNDAYS`, `REQUIRE_OPTOUT_FOOTER`, `AUTO_REPLY_ENABLED`, `CALCOM_LINK`, `DEMO_VIDEO_URL`, `STRIPE_PAYMENT_LINK`, `STRIPE_WEBHOOK_SECRET`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `FROM_EMAIL`, `FROM_NAME` | `DAILY_EMAIL_LIMIT` defaults to `30` per inbox/day |
| **Enrichment & Discovery (Optional)** | `APOLLO_API_KEY`, `HUNTER_API_KEY`, `ANYMAILFINDER_API_KEY`, `SERPER_API_KEY`, `APIFY_API_TOKEN`, `X_BEARER_TOKEN`, `LINKEDIN_LI_AT` | Can also be set dynamically via `/api/setup/apollo` or `/setplatform` |
| **Notifications & Dot Access** | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ADMIN_TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL`, `NTFY_TOPIC`, `ALERT_EMAIL` | `ADMIN_TELEGRAM_CHAT_ID` / `TELEGRAM_CHAT_ID` whitelist Telegram Dot operators |

> **Security Hygiene:** Never commit `.env`, `data/*.db*`, or mailbox app passwords. Bind port `8000` to localhost, WireGuard/Tailscale, or behind an authenticated reverse proxy on public hosts.

---

## Linux VPS & Container Deployment

### Option 1: Ubuntu / Debian `systemd` Service (`x86_64` / `ARM64`)
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
bash deploy/install_vps.sh
```
Creates `.venv`, installs dependencies, seeds `.env` from `.env.example`, and enables `/etc/systemd/system/outboundos.service`.

### Option 2: Docker Compose
```bash
cp .env.example .env
docker compose up -d --build
```
Mounts `./data:/app/data` and `./logs:/app/logs` persistently on port `8000`.

### Network Ports
- **Required outbound:** TCP **`587`** (STARTTLS), **`465`** (SMTPS), **`993`** (IMAPS), and UDP/TCP **`53`** (DNS MX/SPF/DMARC).
- **Port `25` handling:** `core/nominative_enricher.py` automatically detects blocked outbound TCP `25` on residential/cloud networks and switches cleanly to DNS MX + workspace pattern scoring without generating false bounces.

---

## Testing & Verification

Byte-compile check and full automated suite (**54 tests** covering SQLite migrations/WAL, `HealthGate` 24h/72h quarantines, `SalesQAGate`, delivery failure matrix, P2P warmup auto-graduation, multi-campaign pool isolation, Own-Apollo/Playwright rescue, DP slug segmentation, NVIDIA NIM failover, `IntentHunter`/`BuyingSignalHunter`, multi-turn trial closing, strict `human_handoff = 1` isolation, `HumanFollowupTracker`, `LookalikeEngine`, CRM stage workflows, and Personal Dot controls):

```powershell
# Windows
.\.venv\Scripts\python.exe -m compileall -q app.py database.py config.py core scrapers generator auditor tests
.\.venv\Scripts\python.exe -u -m unittest discover -s tests -v

# macOS / Linux
.venv/bin/python -m compileall -q app.py database.py config.py core scrapers generator auditor tests
.venv/bin/python -u -m unittest discover -s tests -v
```

---

## Repository Layout

```text
├── app.py                          # FastAPI application, web UI routes, REST API & webhooks
├── chat.py                         # Interactive terminal targeting strategist CLI
├── config.py                       # Pydantic environment configuration loader
├── database.py                     # SQLite schema, migrations, WAL pragmas & safe upserts
├── run_daemon.pyw                  # Cross-platform daemon supervisor, PID lock & 5 MB log rotator
├── restart_agent.bat               # Windows one-click daemon stop/restart/healthcheck
├── start_gtm_agent.bat             # Windows silent daemon launcher
├── requirements.txt                # Python dependencies
├── .env.example                    # Environment configuration template
├── Dockerfile                      # Python 3.12-slim container image
├── docker-compose.yml              # Persistent container service definition
├── deploy/install_vps.sh           # Ubuntu/Debian systemd provisioning script
├── core/
│   ├── account_pool.py             # Fleet rotation, 28d/14d/0d ramps & 72h HealthGate
│   ├── ae_deal_room.py             # Pre-call deal briefs & objection playbooks
│   ├── apollo_engine.py            # Own-Apollo Chromium rescue + optional Apollo/Hunter APIs
│   ├── auto_scheduler.py           # Adaptive <=150m wave loop, 90s IMAP listener, WAL backups & 60d checkpoint
│   ├── campaign_profile.py         # Mode, sender & inbox pool isolation resolver
│   ├── clean_copywriter.py         # Grounded 1-of-1 copy, greeting sanitizer & dynamic industry resolver
│   ├── crm_engine.py               # Pipeline board, lead drawer & Hunter queue bridge
│   ├── delivery_recovery.py        # RFC 3464 DSN classifier, block caps & verified bounce rescue
│   ├── domain_onboarder.py         # Bulk inbox importer, warmup capacity math & sender DNS audits
│   ├── feedback_loop.py            # SecondBrainOS unit economics & per-mode angle evolution
│   ├── human_followup_tracker.py   # 5-step spaced Telegram reminders for manual handoffs
│   ├── human_lead_finder.py        # Website contact & decision-maker extractor
│   ├── hunter_engine.py            # DNS MX/Null-MX/SPF/DMARC checks & catch-all confidence scoring
│   ├── imap_poller.py              # IMAP poller, quoted folder handling, DSNs, Calendly & Sent Mail sync
│   ├── lead_replenisher.py         # Discovery waterfall, DP slug segmentation, site-intel & buyer gates
│   ├── llm_client.py               # Priority-gated 10-provider LLM failover router with cooldown cache
│   ├── lookalike_engine.py         # Winning-client DNA twin scoring & franchise/call-center screen
│   ├── multichannel_assist.py      # 1-of-1 LinkedIn & social DM queue builder
│   ├── nominative_enricher.py      # Corporate email pattern generator & SMTP RCPT probe
│   ├── notifier.py                 # Key-deduped Telegram, Discord, ntfy & email alerts
│   ├── orchestrator.py             # End-to-end campaign launch orchestrator
│   ├── peer_warmup_engine.py       # P2P warmup round generator, auto-graduation & spam/star sweeper
│   ├── planner.py                  # GTM strategy & multi-touch cadence planner
│   ├── power_manager.py            # Windows stay-awake execution state guard
│   ├── prospect_actions.py         # Autonomous non-handoff reply actions & preview delivery
│   ├── reactivation_agent.py       # One-shot silent lead reactivation & 7d archival
│   ├── reply_agent.py              # Pre-LLM shields, money/purchase handoff detector & trial closer
│   ├── revops_intel.py             # Executive funnel metrics & step attribution
│   ├── safe_mailer.py              # Pre-flight MX, suppression, handoff & SMTP dispatcher
│   ├── sales_qa_gate.py            # Deterministic + LLM pre-send copy quality gate
│   ├── sequence_manager.py         # 4-touch cadence & full-fleet parallel <=150-180m wave dispatcher
│   ├── targeting_chat.py           # Conversational ICP onboarding agent
│   ├── telegram_dot.py             # Bidirectional Telegram & /dot console control plane
│   └── timezone_helper.py          # Regional & learned industry peak-window scheduler
├── scrapers/
│   ├── buying_signal_hunter.py     # Public buying-pain search, off-niche filter & OSM fallback
│   ├── crawl_engine.py             # Bounded async multi-page website crawler
│   ├── intent_hunter.py            # Bottleneck-role hiring intent scraper
│   ├── lead_discovery.py           # Poison-filtered SERP & OpenStreetMap US discovery
│   ├── social_bio_hunter.py        # 30–90d active social/developer/news lead finder
│   └── social_reach.py             # Social profile & website recency extractor
├── auditor/
│   └── pain_point_engine.py        # Website diagnostic pain-point analyzer
├── generator/
│   ├── copywriter.py               # Structured sequence copy synthesizer
│   ├── dossier_builder.py          # Pre-call prospect dossier generator
│   └── funnel_builder.py           # Per-lead audit HTML funnel generator
├── static/screenshots/             # Workspace walkthrough GIF & UI screenshots
├── templates/                      # FastAPI Jinja/HTML views (dashboard, chat, dot, followups, crm)
└── tests/
    └── test_core_suite.py          # 54-test unit & integration suite
```

---

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md) for local development guidelines. Released under [LICENSE](LICENSE) (MIT License) — if OutboundOS helps power your outbound infrastructure, consider starring the repository!
