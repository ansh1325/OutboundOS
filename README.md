# OutboundOS

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js 15](https://img.shields.io/badge/Product_UI-Next.js_15_%2B_TS-000000?style=flat-square&logo=nextdotjs&logoColor=white)](products/flowsentinel/)
[![Storage](https://img.shields.io/badge/Storage-SQLite_WAL_%2B_PostgreSQL-003B57?style=flat-square)](database.py)
[![Tests](https://img.shields.io/badge/Verified-87_Python_%2B_4_Vitest_%2B_Playwright_E2E-2EA44F?style=flat-square)](#-testing--verification)
[![Docker Ready](https://img.shields.io/badge/Docker-ARM64_%2F_x86__64-2496ED?style=flat-square&logo=docker&logoColor=white)](Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

**End-to-end autonomous revenue engine combining multi-channel cold outbound infrastructure (`100,000+ emails/day` capable architecture), multi-platform AI social & short-form video growth, autonomous reply closing, and a self-serve Next.js SaaS product ([`products/flowsentinel`](products/flowsentinel/)).**

---

## What OutboundOS Has Become

What began as an automated cold-email sender has evolved into a **three-plane autonomous customer-acquisition and self-serve monetization system**:

1. **Plane 1 — High-Deliverability Email & Multi-Campaign Acquisition Engine (`FastAPI` + `SQLite WAL`)**
   - Manages isolated campaigns (`/campaigns`) across distinct verticals (`missed_call_restoration`, `general_b2b`, `job_search`, `enterprise_abm`, `custom`) with separate persona rules, copy directives, inline/attached Media Vault assets (`.gif`/`.png`/`.jpg`/`.webp`), and inbox pool tags.
   - Audits `MX`, `SPF`, `DKIM`, and `DMARC` across domains (`/api/domains/dns-audit`), runs multi-stakeholder contact permutation (`cc_chain` or `separate` threads with automatic sibling stop-on-reply), enforces `<= 30` emails/inbox/day, scales across `1,000–3,334+` mailboxes via `O(1)` prefetched telemetry (`64`-thread `ThreadPoolExecutor` + horizontal worker sharding & HTTP leases), and protects domain reputation via a tiered `1% / 2% / 3% / 5%` bounce HealthGate.

2. **Plane 2 — Multi-Platform Social Reachout & AI Video Content Engine (`/social`)**
   - Operates a separate multi-platform social account pool (`twitter`/X, `instagram`, `linkedin`, `youtube_shorts`, `tiktok`, `reddit`, `skool`, and inbound-only `facebook_page`) cleanly decoupled from Gmail's `30/day` cap, with bulk pool loading (`POST /api/social/accounts/bulk` for `30–100+` accounts), human randomized gaps, burst rest breaks, Playwright persistent logins, and a `1-Click Assisted DM` cockpit when 2FA/CAPTCHA pauses auto-send.
   - Includes `core/social_content_engine.py`: an **AI Reels & YouTube Shorts Video Factory** that generates short-form video scripts, renders `9:16` (`540x960`) 4-scene animated `.gif` teasers via Pillow, schedules batches across accounts, runs safe sibling cross-account interaction waves (`likes` + contextual comments within `SocialAccountPool` caps), converts public post comments/keywords into `social_leads` + Comment-to-DM proof replies, and runs a closed-loop hook evolution cycle in `second_brain_memory`.

3. **Plane 3 — Zero-Call Self-Serve Conversion Product (`products/flowsentinel/`) & Service Delivery (`service_delivery/`, `client-dispatch-portal/`)**
   - Cold emails, social DMs, Reels, and YouTube Shorts route prospects straight to **FlowSentinel** (`products/flowsentinel/`), a hardened Next.js 15 + React 19 + Drizzle ORM + PostgreSQL (`Neon` / `PGlite`) SaaS where prospects inspect their live conversion funnel (HTTP latency, TLS expiry, HTML forms, Calendly/Cal.com widgets, Stripe/Shopify tags, `MX/SPF/DMARC`) in `<20s` with zero signup (`/?url=...`), sign up self-serve (`/login`), monitor URLs continuously with hash-chained audit ledgers (`/dashboard`), share public `/report/[slug]` pages, and upgrade via idempotent Dodo Payments / Stripe / PayPal webhooks (`$39/mo` Starter / `$79/mo` Growth) with zero human calls required.
   - Also includes missed-call SMS/photo dispatch routing (`service_delivery/emergency_intake_app.py` and `client-dispatch-portal/`) with Twilio webhook verification and magic-byte upload validation.

---

## Primary Use Cases

| Use Case | How OutboundOS Executes It |
| :--- | :--- |
| **B2B SaaS / Enterprise Outbound (`/campaigns`)** | Discovers up to 4 verified decision-makers per domain (`/api/hunter/stakeholders`), personalizes with live site signals & proof of work, sends plain-text or `cc_chain` sequences Mon–Fri `5 AM–12 PM`, attaches product walkthrough GIFs on follow-ups, and logs conversion funnel analytics per step/angle/subject. |
| **Self-Serve SaaS Customer Acquisition (`FlowSentinel` + `/social`)** | Hunts intent leads or publishes AI vertical Reels/Shorts with Comment-to-DM keyword triggers (`GUIDE`, `FLOW`), drops commenters/repliers onto a zero-signup `<20s` live site check (`LiveProofWorkbench`), and lets buyers activate free/paid monitors 100% self-serve. |
| **Multi-Account Creator/Product Distribution (`/social`)** | Bulk-onboards `30–100+` accounts across X, Instagram, YouTube Shorts, TikTok, and LinkedIn; coordinates staggered peer engagement within safe limits; tracks views/comments/DM triggers/conversions; and promotes winning hook angles into future scripts and DM copy. |
| **Local Trade & Service Lead Recovery (`service_delivery/`)** | Targets local plumbing/HVAC/restoration firms, handles missed calls via Twilio TwiML webhooks, captures homeowner damage photos via `/intake/{slug}`, and routes alerts across SMS, SMTP/Resend, and Telegram. |
| **Technical Job / Internship Search (`job_search`)** | Uses `strict_inbox_isolation` on `career`-tagged mailboxes and dedicated `second_brain_memory` (`campaign_mode='job_search'`) so career outreach never mixes with commercial campaigns. |

---

## Core Architectural Invariants

1. **Strict Human-Handoff Isolation (`human_handoff = 1`):** Triggered only when a lead explicitly requests a call/meeting or raises pricing/invoice/payment/custom contract questions (`is_money_or_purchase_inquiry()`). Blocked at SQL query level, `SafeMailer`, `AutonomousReactivationAgent`, and `follow_up_stalled_warm_prospects()`.
2. **Tiered Deliverability & `1% / 2% / 3% / 5%` Bounce Shield:** Enforces `<= 30` cold emails/inbox/day, 21-day new-inbox pure warmup (`mode=1`), `600s` intra-inbox gap (`<= 150–180m` full fleet wave), `OPEN_TRACKING_ENABLED = False`, `0` links in Touch #1, `followups_per_lead = 4` default cap, standby backup inbox auto-promotion, domain-level bounce aggregation across shared domains, `>= 3%` 1/day throttling, and `>= 5%` 72h warmup quarantine.
3. **Closed-Loop Outcome Learning (`SecondBrainOS`):** Separately evolves email/reply hooks (`campaign_mode`) and short-form content/DM hooks (`campaign_mode='social_content'`) from empirical reply, booking, DM-trigger, and conversion telemetry while auto-retiring 0-reply patterns after `>= 50` sends.
4. **Red-Team Security & Fail-Closed Boundaries:**
   - **SSRF Protection (`ssrf-fetch.ts`, `alerts.ts`, `crawl_engine.py`):** Strips IPv6 `[...]` brackets & trailing root dots (`localhost.`), expands full 8-hextet IPv6 (`::1`, `::ffff:XXYY:ZZWW`, `fe80::/10`, `fc00::/7`, `64:ff9b::/96`), pins socket DNS resolution (`createPinnedLookup`), rejects HTTP `3xx` redirects on webhook alerts (`safePostJsonWebhook`), and validates Playwright crawl targets upfront.
   - **Auth, CSRF & Rate-Limit Defense (`origin.ts`, `auth.ts`, `rate-limit.ts`, `app.py`):** Rejects untrusted `X-Forwarded-Host` CSRF pairs, gates proxy IP headers behind deployment config + rightmost hop parsing, applies per-email brute-force throttling + constant-time missing-user `scryptSync`, verifies billing/worker secrets via HMAC timing-safe comparison (failing closed for remote worker calls even if secret is unset), validates uploaded images by binary magic bytes, and emits `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and `Permissions-Policy` security headers.

---

## System Architecture

```mermaid
flowchart TB
    subgraph CP["1. Control Plane & Studios (FastAPI + HTML + Telegram Dot)"]
        UI["Mission Control (/), Campaigns (/campaigns), Social (/social), CRM (/crm), Dot (/dot), Follow-ups (/followups)"]
        Dot["Personal Dot & 60d Checkpoint (telegram_dot.py)"]
        Bot["Targeting Strategist (/chat, targeting_chat.py)"]
    end

    subgraph DISC["2. Discovery, DNS & Enrichment Pipeline"]
        Hunters["BuyingSignal, IntentHunter, SocialBios, SocialMassHunter, Maps, OSM, ApolloEngine"]
        DNS["MX / SPF / DKIM / DMARC Auditor & Bulk Permutator (domain_onboarder.py, hunter_engine.py)"]
        QA["1-of-1 Copywriter + Media Vault + SalesQAGate"]
    end

    subgraph EXEC["3. Parallel Dispatch, Pacing & Worker Scaling"]
        Sched["AutoScheduler (<=150m email wave, 90s IMAP poller, 30m social content/brain cycle, 12h WAL checkpoint)"]
        Pool["O(1) AccountPool (3,334+ inboxes, 1/2/3/5% HealthGate) + SocialAccountPool (X, IG, LI, Shorts, TikTok, Reddit, FB)"]
        Mail["SafeMailer (ThreadPoolExecutor=64) & WorkerClusterManager (Shards + HTTP Leases)"]
        Content["SocialContentEngine (AI 9:16 Video Scripts, Pillow GIF Renderer, Peer Engage Pods, Comment-to-DM)"]
    end

    subgraph CLOSE["4. Autonomous Reply Closer, Learning & Self-Serve SaaS"]
        Imap["IMAPPoller & SocialReplyPoller -> ReplyAgent (TZ exact slots, stalled warm follow-ups, handoff=1)"]
        Brain["SecondBrainOS (second_brain_memory scoped by campaign_mode + social_content)"]
        FS["FlowSentinel SaaS (products/flowsentinel: Next.js 15, Pinned SSRF Scanner, Drizzle PG, Hash Audit Ledger, Idempotent Webhooks)"]
    end

    CP --> DISC
    DISC --> QA --> EXEC
    Sched --> Pool --> Mail
    Sched --> Content
    Mail --> Imap --> CLOSE
    Content --> Imap
    CLOSE --> Brain --> QA
    CLOSE --> FS
```

### Horizontal Scaling Blueprint (`docs/SCALE_100K_AND_AUTONOMOUS_CLOSER.md`)
Details the verified capacity math and multi-node topology for `30/day` (`1` inbox) -> `3,000/day` (`100` inboxes) -> `100,000/day` (`3,334+` inboxes across `WORKER_SHARD_TOTAL >= 4` nodes, `O(1)` 4-query `_prefetch_bulk_telemetry()`, `SMTP_IO_MAX_WORKERS=64`, and HTTP worker leases via `/api/workers/*`) as well as PostgreSQL + PgBouncer + Redis multi-server cutover guidance beyond `30k–100k/day`.

---

## Table of Contents

- [What OutboundOS Has Become](#what-outboundos-has-become)
- [Primary Use Cases](#primary-use-cases)
- [Core Architectural Invariants](#core-architectural-invariants)
- [System Architecture](#system-architecture)
- [Quick Start](#quick-start)
- [Engineering Deep Dive](#engineering-deep-dive)
- [Web UI & REST API Surface](#web-ui--rest-api-surface)
- [Configuration](#configuration)
- [Linux VPS & Container Deployment](#linux-vps--container-deployment)
- [Testing & Verification](#testing--verification)
- [Repository Layout](#repository-layout)

---

## Quick Start

### 1. OutboundOS Backend & Control Plane

**Windows (PowerShell):**
```powershell
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

**macOS / Linux:**
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
.venv/bin/python -m playwright install chromium
.venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

**Persistent Windows Background Daemon:** Run `restart_agent.bat` (stops gracefully via `run_daemon.pyw --stop`, launches supervised uvicorn + `AutoScheduler` + `TelegramDot` with `logs/agent_daemon.log` rotation). Set `GTM_NO_BROWSER=1` to skip auto-opening the browser tab.

### 2. FlowSentinel Self-Serve SaaS (`products/flowsentinel/`)

```bash
cd products/flowsentinel
npm install
cp .env.example .env   # set AUTH_SECRET, DATABASE_URL, CRON_SECRET, billing secrets
npm run dev            # local PGlite works automatically in dev; PostgreSQL required in prod
```

---

## Engineering Deep Dive

### 1. Multi-Campaign Isolation & Campaigns Studio (`/campaigns`)
- `core/campaign_profile.py` resolves isolated campaign profiles (`missed_call_restoration`, `general_b2b`, `job_search`, `enterprise_abm`, `custom`) while `core/campaign_media.py` merges persona rules (`followups_per_lead`, `daily_cap_override`, `min_lead_score`, `multi_thread_enabled`, `multi_thread_mode`, `proof_of_work`, `why_now_hook`, `media_mode`, `media_steps`, `media_files`).
- `core/campaign_analytics.py` (`CampaignAnalyticsEngine`) computes campaign-level conversion funnels, per-step delivery/reply/bounce rates, top performing angles/subject patterns, and inbox pool capacity.

### 2. 100K/Day Fleet Scaling & `1% / 2% / 3% / 5%` HealthGate
- `database.bulk_upsert_email_accounts()` inserts `1,000–3,500+` mailboxes in a single transaction, and `AccountPoolManager._prefetch_bulk_telemetry()` aggregates today's sends, warmup sends, active age, 7-day bounce/block rates, and custom-domain health across the entire fleet in **4 SQL `GROUP BY` queries** (`O(1)` vs `N+1`).
- `AccountPoolManager` applies strict `< 1%` bounce thresholds: `>= 1.5%/2` (`edge`, warns), `>= 3%/3` (`cut_1_per_day`, throttles inbox/domain to 1/day + promotes backup), and `>= 5%/3` or `5+` bounces (`cooked`, 72h `warmup_only` quarantine + backup failover).
- `SafeMailer` uses a dedicated `ThreadPoolExecutor(max_workers=SMTP_IO_MAX_WORKERS)` (default `64`) and enforces `WORKER_SHARD_INDEX` / `WORKER_SHARD_TOTAL` (`account_id % total == idx`) plus remote worker HTTP job leases in `core/worker_cluster.py`.

### 3. Enterprise 4-Stakeholder Permutation & Domain Auth (`ApolloEngine`, `domain_onboarder.py`)
- `audit_domain_dns()` / `check_sender_domains_dns_health()` inspect live MX, SPF (`v=spf1`), common DKIM selectors, and DMARC (`_dmarc.<domain>`) with actionable remediation snippets.
- `ApolloEngine.search_company_stakeholders()` and `permute_and_verify_people()` generate executive email patterns, validate via SMTP/DNS, support both `separate` and `cc_chain` multi-threading, and halt sibling contacts cleanly once any colleague at the domain replies or ops out.

### 4. Multi-Platform Mass Social Pool, AI Reels/Shorts & Comment-to-DM (`/social`)
- **`SocialAccountPool` (`core/social_pool.py`):** Tracks independent limits across `instagram`, `twitter`, `linkedin`, `youtube_shorts`, `tiktok`, `reddit`, `skool`, and `facebook_page` (`0` cold DMs for FB Pages / Shorts — comment/inbound only), enforcing active age ramps, burst cooldowns (`break_until`), session hours, and backup promotion on login/2FA/CAPTCHA alerts (zero CAPTCHA bypasses).
- **`core/social_content_engine.py`:**
  - `generate_content_batch()`: Generates product scripts using winning/pruned memories from `second_brain_memory`, renders `9:16` (`540x960`) animated `.gif` teasers via Pillow (`render_vertical_teaser_gif`), and schedules across up to `250` active accounts.
  - `run_cross_account_engagement_wave()`: Triggers staggered likes and varied comments from sibling platform accounts strictly inside `calculate_effective_engage_limit()` caps.
  - `handle_post_comment()`: Matches trigger keywords (`GUIDE`, `FLOW`, etc.), stops on opt-outs, crafts public replies, adds commenters to `social_leads`, and queues self-serve Comment-to-DM proof messages in `social_outreach` (or inline public links on YouTube Shorts).
  - `evolve_social_content_brain()` + `run_scheduled_post_and_engagement_cycle()`: Scores `hook_angle` buckets per 1,000 views by conversions, DM triggers, comments, and likes, persisting top hooks and pruned angles to `second_brain_memory` (`campaign_mode='social_content'`). Both content generation and DM copy (`core/social_copywriter.py`) read these evolving learnings.

### 5. 90s IMAP Poller, Autonomous Warm Closer & 10-Provider LLM Router
- `IMAPPoller` scans all active inboxes (including properly quoted `[Gmail]/Spam` and `"Junk Email"`), classifies bounces vs auto-acks vs genuine human replies via `ReplyAgent`, books exact timezone slots without cold calendar links, follows up stalled warm threads (`follow_up_stalled_warm_prospects`, max 2 nudges across +48h / +120h), and hands off strictly when money/contracts/explicit meeting requests arise.
- `core/llm_client.py` fails over dynamically across `Zhipu GLM` -> `Groq` (priority-gated multi-key rotation) -> `Cerebras` -> `Gemini` (`2.5-flash`, `3-flash`, `gemma-4`) -> `NVIDIA NIM` -> `SambaNova` -> `Mistral` -> `OpenRouter` -> `OpenAI` -> `Anthropic` -> `Ollama` (`>= 7B`).

### 6. FlowSentinel Self-Serve SaaS (`products/flowsentinel/`)
- **Database (`src/db/schema.ts`, `src/db/index.ts`):** `users`, `workspaces`, `workspace_members`, `sessions`, `monitors`, `check_runs`, `audit_ledger` (SHA-256 hash chain with Postgres advisory locks `pg_advisory_xact_lock`), `alert_channels`, `processed_payment_events`, and `rate_limit_buckets`. Supports Neon/Postgres in production and PGlite in local dev/testing (failing closed in production when `DATABASE_URL` or `AUTH_SECRET` is missing).
- **Security Controls:** Pinned-DNS SSRF fetcher (`ssrf-fetch.ts`) blocking IPv4/IPv6 private/mapped/NAT64/trailing-dot/port tricks, webhook redirect blocking (`safePostJsonWebhook`), timing-safe HMAC checks across Stripe/Dodo/PayPal/Cron, `X-Forwarded-Host` allowlist CSRF protection (`origin.ts`), CSP & security headers (`next.config.ts`), and responsive WCAG AA UI (`LiveProofWorkbench.tsx`, `DashboardClient.tsx`).

### 7. Unified `BloodBrowser` Discovery, Tool & MCP Layer (`core/blood_browser.py`, `core/blood_browser_mcp.py`)
- **Primary Crawler (`scrapers/crawl_engine.py`):** Runs `blood-browser v0.1.12` (~29 MB native headless JS engine) before falling back to Chromium, capturing markdown, structured JSON-LD, external links, and live DOM intelligence (`auditor/pain_point_engine.py`).
- **Full Capabilities & Native MCP Server:** Exposes all 12 tools (`bb_doctor`, `bb_render`, `bb_markdown`, `bb_extract` + presets, `bb_eval`, `bb_links`, `bb_metadata`, `bb_tables` JSON/CSV, `bb_screenshot`, `bb_pdf`, `bb_inspect_lead_page`, `bb_harvest_leads`) including ordered `--actions` (`fill`/`type`/`click`/`select`/`scroll`/`wait_for`), both natively via stdio JSON-RPC (`core/blood_browser_mcp.py` + `.agents/skills/blood-browser/SKILL.md`) and across OutboundOS API routes + `/crm#blood` workbench.
- **Unlimited Lead Harvester & Autopilot:** `harvest_unlimited_leads()` combines geo-sharded DDG + OpenStreetMap + directory outbound-link expansion, parallel Wave-1 JS rendering (`-j N`), Wave-2 `/contact` + `/about` hops, email deobfuscation, and `verify_domain_mx` filtering — integrated into background autopilot (`core/lead_replenisher.py`), `ApolloEngine` (`playwright_extract_contacts_batch` primary pass), `Hunter` (`core/hunter_engine.py`), `SocialMassHunter` (`scrapers/social_mass_hunter.py`), Telegram Dot (`/scrape`, `/inspect`), and every top nav bar.

---

## Web UI & REST API Surface

### Web Routes (OutboundOS)
| Route | Description |
| :--- | :--- |
| `/` | Mission Control: fleet quota, campaign launch, live log stream, inbox health & lead pool |
| `/campaigns` | Campaigns Studio: per-campaign rules, personas, Media Vault, analytics & DNS/stakeholder tools |
| `/social` | Social Cockpit: 30–100+ handle pool, Mass Hunter, 1-Click Assisted DM queue & AI Reels/Shorts Studio |
| `/dot` | Browser console mirroring Personal Telegram Dot commands, approvals & standing memory |
| `/crm` | Close/Pipedrive Kanban, thread viewer, Hunter domain enricher, custom video drawer & **🩸 Blood Browser** unlimited scraper/DOM inspector |
| `/followups` | 4-touch cadence queue, reply triage & account recovery health |
| `/chat` | Conversational ICP setup & bulk domain onboarding wizard |
| `/activate/{slug}` / `/audit/{slug}` | Client self-onboarding checkout bridge & dynamic teardown pages |

### Key API Endpoints ([app.py](app.py))
- **Core & Campaigns:** `/api/launch-campaign`, `/api/pool-stats`, `/api/campaigns`, `/api/campaigns/analytics`, `/api/campaigns/{id}/rules`, `/api/campaigns/{id}/media`, `/api/campaigns/{id}/media/builtin`, `/api/domains/dns-audit`, `/api/hunter/permute-verify`, `/api/hunter/stakeholders`
- **BloodBrowser All-Capabilities & Unlimited Scraper:** `/api/blood-browser/status`, `/api/blood-browser/harvest`, `/api/blood-browser/inspect`, `/api/blood-browser/run`, `/api/blood-browser/screenshot`, `/api/blood-browser/pdf`, `/api/blood-browser/media/{filename}`
- **Social & AI Video Content:** `/api/social/summary`, `/api/social/accounts`, `/api/social/accounts/bulk`, `/api/social/hunt`, `/api/social/sync-from-email`, `/api/social/wave`, `/api/social/queue`, `/api/social/inbound`, `/api/social/poll-replies`, `/api/social/pause`, `/api/social/content/posts`, `/api/social/content/generate`, `/api/social/content/{id}/engage-wave`, `/api/social/content/{id}/comment`, `/api/social/content/{id}/metrics`, `/api/social/content/evolve`, `/api/social/content/media/{filename}`
- **Distributed Workers & Scheduler:** `/api/workers/status`, `/api/workers/register`, `/api/workers/lease-jobs`, `/api/workers/report-result`, `/api/workers/lease-email-jobs`, `/api/workers/report-email-result`, `/api/scheduler/status`, `/api/scheduler/trigger`, `/api/kill-switch`
- **CRM, Replies & Webhooks:** `/api/crm/*`, `/api/imap/poll`, `/api/handle-reply`, `/api/second-brain/evolve`, `/api/webhooks/calendly`, `/api/webhooks/stripe-onboard`, `/api/dot/*`

### FlowSentinel Next.js API Endpoints (`products/flowsentinel/src/app/api/`)
- `POST /api/scan`, `GET /api/health`
- `POST /api/auth/{signup,login,logout}`
- `GET|POST /api/monitors`, `GET|PATCH|DELETE /api/monitors/[id]`
- `GET|POST|DELETE /api/alerts`, `POST /api/cron/run-checks`
- `POST /api/billing/checkout`, `POST /api/billing/webhook/{dodo,stripe,paypal}`

---

## Configuration

Copy `.env.example` to `.env` in root (and `products/flowsentinel/.env.example` to `products/flowsentinel/.env`):

- **OutboundOS Core:** `DATABASE_PATH`, `PUBLIC_BASE_URL`, `DAILY_EMAIL_LIMIT` (`<=30`), `PORTAL_PREVIEW_BASE_URL`, `OFFER_MONTHLY_PRICE`, `WORKER_SHARD_INDEX`, `WORKER_SHARD_TOTAL`, `SMTP_IO_MAX_WORKERS`, `OUTBOUND_WORKER_SECRET` (or `CRON_SECRET`), `TELEGRAM_BOT_TOKEN`, `ADMIN_TELEGRAM_CHAT_ID`, plus LLM keys (`GROQ_API_KEY`, `GEMINI_API_KEY`, `NVIDIA_API_KEY`, etc.).
- **FlowSentinel Production:** `DATABASE_URL` (PostgreSQL/Neon), `AUTH_SECRET` (`32+` random bytes), `CRON_SECRET`, `NEXT_PUBLIC_APP_URL`, `ALLOWED_APP_HOSTS`, `TRUST_PROXY_HEADERS=1`, and payment provider keys (`DODO_*` / `STRIPE_*` / `PAYPAL_*`).

---

## Linux VPS & Container Deployment

- **Ubuntu/Debian `systemd` (`x86_64` / `ARM64`):** `bash deploy/install_vps.sh`
- **Docker Compose:** `cp .env.example .env && docker compose up -d --build` (`./data` and `./logs` mounted persistently on port `8000`).
- **Required Outbound Ports:** TCP `587` (STARTTLS), `465` (SMTPS), `993` (IMAPS), `53` (DNS). TCP `25` blocks are auto-detected cleanly by `core/nominative_enricher.py`.

---

## Testing & Verification

### OutboundOS (`87` Automated Unit, Integration, Red-Team & Playwright Browser Tests)
```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py database.py core scrapers tests
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
- `tests/test_core_suite.py`: Core deliverability shields, `HealthGate`, P2P warmup, `SalesQAGate`, IMAP poller, `ReplyAgent`, `SecondBrainOS`, `LookalikeEngine`, Telegram Dot, and 60-day checkpoint.
- `tests/test_campaigns_analytics_media.py`: Isolated campaigns, `CampaignAnalyticsEngine`, Media Vault GIF/image sends, DNS `MX/SPF/DMARC` audits, 4-stakeholder enterprise permutations, `3,334+` inbox scaling (`100k/day` sharding & worker leases), and autonomous warm closer nudges.
- `tests/test_social_content_engine.py`: Bulk `30+` account loading, `9:16` Pillow GIF rendering, cross-account engagement caps/cooldowns, keyword Comment-to-DM & opt-out suppression, and `SecondBrainOS` hook evolution.
- `tests/test_blood_browser.py`: `blood-browser v0.1.12` binary discovery/doctor status, offline `--html` JS DOM + JSON-LD extraction, ordered `--actions` (`fill`+`click`), `eval`, `extract`, `tables` CSV, `links`, `metadata`, live PDF + `/api/blood-browser/run` + `/pdf`, live stdio MCP JSON-RPC server (`12` tools), SSRF & CLI flag injection blocking, path-traversal capture guard, multi-wave `harvest_unlimited_leads`, `crawl_website` + `ApolloEngine` + `SocialMassHunter` + `TelegramDot` `/scrape` & `/inspect` + `/crm#blood`.
- `tests/test_security_and_redteam.py`: Security headers, fail-closed worker auth, crawl SSRF blocking, DOM XSS / `safeUrl()` template checks, 4-step sequence caps, and live Uvicorn + Playwright desktop (`1440x900`) & mobile (`390x844`) responsive E2E across all 8 UI pages.

### FlowSentinel (`TypeScript`, `ESLint`, `Vitest`, `Next.js Build`, `Playwright + @axe-core/playwright`)
```bash
cd products/flowsentinel
npm run typecheck
npm run lint
npm test          # Vitest SSRF, CSRF, IDOR, webhook idempotency, ACID quota locks & brute-force tests
npm run build
npm run test:e2e  # Live built Next.js desktop (1440x900) + mobile (390x844) + axe-core WCAG AA audit
```

---

## Repository Layout

```text
├── app.py                              # FastAPI server, middleware, UI routes, worker & webhook APIs
├── config.py                           # Pydantic settings, shard indices & concurrency config
├── database.py                         # SQLite WAL schema, bulk upserts & social/content tables
├── chat.py / run_daemon.pyw            # Terminal targeting CLI & persistent Windows supervisor
├── restart_agent.bat / start_gtm_agent.bat
├── core/
│   ├── account_pool.py                 # O(1) bulk telemetry pool, 1/2/3/5% HealthGate & shard isolation
│   ├── apollo_engine.py                # 4-stakeholder permutation verifier & Chromium rescue
│   ├── auto_scheduler.py               # <=150m email waves, 90s IMAP listener, 30m social content loop & 60d check
│   ├── blood_browser.py                # Native blood-browser v0.1.12 (~29MB) parallel crawler, multi-wave unlimited lead harvester & DOM/screenshot inspector
│   ├── campaign_analytics.py           # Multi-campaign funnels, step/angle/subject attribution
│   ├── campaign_media.py               # Per-campaign persona rules & magic-byte validated Media Vault
│   ├── campaign_profile.py             # Vertical isolation resolver
│   ├── clean_copywriter.py             # Grounded 1-of-1 copywriter (0 links Touch 1, lowercase subjects)
│   ├── domain_onboarder.py             # Bulk text/CSV inbox importer & MX/SPF/DKIM/DMARC auditor
│   ├── feedback_loop.py                # SecondBrainOS outcome learning scoped by campaign_mode
│   ├── hunter_engine.py                # RFC 7505 Null-MX, SMTP verify & buyer qualification gates
│   ├── imap_poller.py                  # Async IMAP listener (4–64 workers), DSN classifier & Sent sync
│   ├── lead_replenisher.py             # Discovery waterfall, DP slug segmentation & site-intel extractor
│   ├── llm_client.py                   # Priority-gated 10-provider + Ollama failover router
│   ├── reply_agent.py                  # Pre-LLM shields, exact TZ slots, warm nudges & handoff=1
│   ├── safe_mailer.py                  # Dedicated 64-thread SMTP dispatcher & pre-send shields
│   ├── sequence_manager.py             # 4-touch cadence, cc_chain multi-threading & <=150–180m fleet burst
│   ├── social_content_engine.py        # AI Reel/Short script + 9:16 GIF generator, peer pods, Comment-to-DM & hook evolution
│   ├── social_copywriter.py / social_pool.py / social_reply_poller.py / social_sequence_manager.py
│   ├── social_drivers/                 # Playwright persistent browser drivers (X, IG, LinkedIn, FB/Reddit fallback)
│   ├── telegram_dot.py                 # Bidirectional Telegram + /dot browser control plane
│   └── worker_cluster.py               # Horizontal HTTP lease coordinator for email & social worker nodes
├── scrapers/                           # BuyingSignal, CrawlEngine (SSRF-guarded), IntentHunter, SocialMassHunter, OSM/Maps
├── auditor/ & generator/               # PainPointEngine, DossierBuilder, Copywriter & FunnelBuilder
├── templates/                          # Tailwind/HTML UIs (dashboard, campaigns, social, dot, crm, followups, chat)
├── docs/SCALE_100K_AND_AUTONOMOUS_CLOSER.md
├── tests/                              # 85-test Python unit, integration, red-team & Playwright E2E suite
└── products/flowsentinel/              # Next.js 15 + Drizzle PostgreSQL zero-call self-serve SaaS product + Vitest & E2E
```

---

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md) and [LICENSE](LICENSE) (MIT License).
