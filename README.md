# ⚡ OutboundOS: Open-Source Autonomous Cold Outreach & Deliverability OS

[![GitHub Stars](https://img.shields.io/github/stars/ansh1325/OutboundOS?style=for-the-badge&logo=github&color=f59e0b)](https://github.com/ansh1325/OutboundOS/stargazers)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](requirements.txt)

**The $0/month, self-hosted alternative to Instantly ($97/mo), Smartlead ($94/mo), and Lemlist ($149/mo).**

> ⭐ Thank you for our first GitHub star! If OutboundOS saves you \$100+/month on cold email SaaS, drop a star on the repo to help other builders find it.

Built with Python, FastAPI, and SQLite (WAL mode). Clone it, paste your free LLM API key right inside the chat UI, connect 1 to 100+ email domains (Namecheap, Gmail/Google Workspace, Outlook, Zoho, or custom SMTP), agree on your ideal target customer in plain English, and let OutboundOS run **24/7** on your laptop or an **Oracle Cloud Always Free 24 GB RAM VPS**.

---

## 📸 Workspace Preview

![OutboundOS Live Walkthrough](static/screenshots/outboundos-demo.gif)

| Antigravity-Style Targeting Chat (`/chat`) | Bulk Connect 1–100+ Domains & Warmup Math |
|---|---|
| ![OutboundOS Targeting Chat](static/screenshots/chat-workspace.png) | ![Bulk Domain Onboarding](static/screenshots/connect-domains.png) |

---

## 🟢 Start Here in 3 Steps (No Coding Required)

> **⚡ Even Easier (Using Antigravity, Cursor, or Claude Code):**
> Just paste `https://github.com/ansh1325/OutboundOS.git` into **Antigravity**, **Cursor**, or **Claude Code** and say:
> *"Clone this repo, set it up for me, and start targeting [your audience]!"*

New to OutboundOS? Or follow these 3 steps yourself and you'll be sending warmed outreach in under 2 minutes:

### Step 1: Download & Start the App
**On Windows (PowerShell):**
```powershell
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

**On Mac / Linux:**
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```
*(Or prefer terminal-only? Run `python chat.py` instead of `uvicorn`.)*

### Step 2: Open Your Browser at `http://localhost:8000/chat`
1. Click **🧠 API Key** (top right) → plug in **whichever model(s) you have access to**:
   - **OpenAI (ChatGPT)**, **Anthropic (Claude)**, **Google Gemini** *(free tier)*, **Groq** *(free tier)*, **OpenRouter**, **Zhipu GLM**, or **Local Llama (Ollama — 100% offline)**.
   - **Automatic Multi-Key Fallback:** You can add multiple keys (or pick **Auto-Fallback**). If one model hits a rate limit, OutboundOS automatically switches to your next key so it keeps running non-stop.
2. Click **🌐 Connect Domains** → pick your provider (**Namecheap**, **Gmail**, **Outlook**, **Zoho**), choose **28-Day** (brand-new domain) or **14-Day** (aged domain) warmup, and paste your accounts (`email,password` — 1 or 100+ lines) → click **Connect All Accounts**.

### Step 3: Tell the AI Who to Target
Type what you're looking for in plain English — even if it's vague (e.g., *"I want to reach out to plumbers"*).
The AI Strategist will ask smart follow-ups until you both agree on the exact customer, location, and offer. When it looks right, just type **`go ahead`** and OutboundOS starts finding leads, verifying MX records, warming up inboxes, and sending automatically!

---

## 🔥 What Just Dropped

- **🙋 1-on-1 Human Handoff, Gmail Sent Sync & 5-Touch Spaced Follow-Up Reminders (`core/human_followup_tracker.py`, `core/imap_poller.py`):**
  - Automatically locks `human_handoff = 1` when a prospect requests a demo/walkthrough or reaches booking/deal stage so AI automation steps back completely.
  - Syncs manual replies you send directly inside Gmail (`[Gmail]/Sent Mail`) and pings you on Telegram at progressive closing intervals (**`+2d → +3d → +4d → +5d → +6d`**, capped at **5 reminders**), then stays quiet permanently unless the prospect replies.
- **📅 Zero-Setup Calendly Auto-Booking Sync (`IMAPPoller` & `POST /api/webhooks/calendly`):**
  - Automatically matches `notifications@calendly.com` and Google Calendar confirmations to your CRM lead, promotes them to `meeting_booked`, cancels queued follow-ups, generates the pre-call brief, and alerts you on Telegram.
- **📊 Unified CRM Pipeline, Hunter Verifier & Live Simulator (`/crm`, `/demo`, `core/crm_engine.py`, `core/hunter_engine.py`):**
  - Full deal pipeline board (`/crm`) with thread timeline, manual in-thread reply composer, 1-on-1 handoff lock, Hunter-equivalent DNS/MX/SPF/DMARC domain inspection, and an interactive `/demo` missed-call simulator.
- **🏢 Full-Stack Autonomous Sales Team Suite:**
  - **VP of Sales Pre-Send QA Gate (`core/sales_qa_gate.py`):** Grades every cold Touch 1–5 email (`0–100`) before SMTP dispatch — blocking spam triggers, unresolved placeholders, raw cold URLs, and fabricated facts, with automatic 1-shot LLM rewrite when needed.
  - **Account Executive (AE) Deal Room & Objection Playbooks (`core/ae_deal_room.py`):** Detects common B2B objections (`answering_service`, `too_busy`, `send_info`, `skeptical_ai`), injects peer-to-peer AE counter-playbooks into `ReplyAgent`, and auto-generates a 15-minute Pre-Call Cheat Sheet in `dossiers` for `MEETING_READY` / `ASYNC_DEAL_READY` leads.
  - **CRO & RevOps Executive Intelligence (`core/revops_intel.py` & `GET /api/revops/executive-summary`):** Live pipeline funnel, conversion rates, sequence step attribution (Touches 1–5), Lead Quality Tiering (`Tier A/B/C`), top-converting subjects, and CRO action recommendations.
  - **Sender Domain SPF/DMARC Health Audit (`GET /api/accounts/dns-health`):** Checks `v=spf1` and `_dmarc.<domain>` DNS TXT records across all active and warmup sender domains.
  - **Enterprise Reliability, RFC Bounce Shield & DB Maintenance:** Deterministic pre-LLM opt-out shield (`unsubscribe`, `stop emailing`), RFC `message/delivery-status` + `X-Failed-Recipients` hard-bounce parsing (`core/imap_poller.py`), doorway/rank-and-rent domain filtering, honest unprobed role-email scoring (`core/hunter_engine.py`), `SecondBrainOS` anti-hallucination guard, 12h SQLite WAL checkpoints with rolling 5-day backups, and transient-network retry protection.
- **💬 Antigravity-Style Targeting Workspace (`/chat` & `python chat.py`):**
  - Configure **any LLM API key** (**OpenAI ChatGPT**, **Anthropic Claude**, **Google Gemini**, **Groq**, **OpenRouter**, **Zhipu GLM**, or **Local Llama via Ollama**) directly in the UI with **Auto-Fallback** across configured keys — plus optional **Anymail Finder** enrichment.
  - Talk to the **AI Targeting Strategist** like ChatGPT/Claude: start vague (*"plumbers"* or *"SaaS"*), let the agent push back, refine niche/location/decision-maker together, and confirm in plain English (*"looks good, start targeting"*) to launch immediately.
- **🎯 5-Engine Lead Discovery & Nominative Enrichment:**
  - Combines **Web SERP + LLM Page Intelligence**, **Catch-All-Safe Nominative Email Permutation (`first.last@domain` via SMTP `RCPT TO`)**, **"Hiring Now" Job Intent Scraping**, and **Instagram / X / Skool Bio Extraction**.
- **🌐 1 to 100+ Bulk Domain Onboarding:**
  - Paste `email,password` / `email:password` lines or upload a `.csv` directly in `/chat` (or paste them straight into the conversation).
  - Auto-detects SMTP settings for **Namecheap PrivateEmail** (`mail.privateemail.com:587`), **Gmail / Google Workspace**, **Outlook / M365**, and **Zoho**.
- **🔥 Transparent 28-Day / 14-Day Warmup & Pool Math:**
  - Choose **28-Day New Domain Ramp**, **14-Day Aged Domain Ramp**, or **No Warmup (Ready Now)** with a **30–35 cold emails/day** max graduated limit per inbox.
  - Built-in **Pool Capacity Calculator** (`GET /api/accounts/warmup-math`) gives honest peer-to-peer warmup numbers for small pools (e.g., 2 accounts = ~3 peer emails/inbox/day) up to 100+ domains (3,000–3,500 cold emails/day).
- **☁️ 24/7 Cloud VPS & Oracle Always Free (24 GB RAM) Ready:**
  - Includes `deploy/install_vps.sh` (`systemd` auto-restart daemon) and multi-arch `Dockerfile` / `docker-compose.yml` for ARM64 & x86_64.

---

## 🆚 OutboundOS vs. Paid Cold Email SaaS

| Capability | Paid SaaS ($97–$149/mo) | **OutboundOS ($0/mo)** |
|---|---|---|
| Multi-Inbox Rotation (1–100+ domains) | Paid per seat/tier | **Unlimited** (`core/account_pool.py`) |
| Peer-to-Peer Warmup + Spam Rescue + Starring | Extra add-on fees | **Built-in ($0)** (`core/peer_warmup_engine.py`) |
| DNS MX + RFC 7505 Null MX Bounce Shield | Separate verification tool | **Built-in** (`core/lead_replenisher.py`, `core/safe_mailer.py`) |
| 2.5-Min IMAP Reply Listener & AI Closer | Manual inbox or expensive AI tier | **Built-in** (`core/imap_poller.py`, `core/reply_agent.py`) |
| Timezone & Industry Peak Windows | Basic schedule | **30+ industry peak windows** (`core/timezone_helper.py`) |
| Self-Healing HealthGate & Cooldowns | Manual unpausing | **Autonomous 24h warmup rest & auto-resume** |

---

## 🌟 Architecture

```mermaid
flowchart TD
    Chat["/chat UI & python chat.py<br/>(API Keys, 1-100+ Domains, ICP Chat)"] --> LeadGen["Multi-Source Lead & Enricher<br/>(SERP, Hiring Intent, Social Bios + Nominative MX)"]
    LeadGen --> Pool["Multi-Inbox Pool & HealthGate<br/>(14d/28d Ramp, 30-35/day Max, 24h Cooldown)"]
    Pool --> Mailer["Paced SMTP Dispatcher<br/>(Round-Robin, 4m/Inbox Cooldown, Jitter)"]
    Mailer --> Scheduler["24/7 Autonomous Scheduler<br/>(Timezone Peak Windows & Boot Catch-Up)"]
    Scheduler --> IMAP["2.5-Min IMAP Poller<br/>(Stop-On-Reply & Spam Rescue + Starring)"]
    IMAP --> Closer["AI Inbound Closer<br/>(Objection Handling & Cal.com/Calendly Booking)"]
    Scheduler --> Warmup["$0 P2P Warmup Mesh<br/>(Auto-Read, Auto-Star, Priority New-Inbox Replies)"]
```

### Core Subsystems (Every Feature Verified in Code)
1. **Multi-Source Lead Discovery & Nominative Enrichment (`core/nominative_enricher.py`, `scrapers/intent_hunter.py`, `scrapers/social_bio_hunter.py`, `core/lead_replenisher.py`):**
   - **Web SERP + LLM Page Intelligence:** Crawls target websites, extracts `{owner_name, owner_title, pitch_angle}` via LLM, and generates personal email patterns (`first@`, `first.last@`, `flast@`) verified against catch-all checks + live SMTP `RCPT TO` probes (with optional `ANYMAILFINDER_API_KEY` fallback).
   - **"Hiring Now" Intent Hunter:** Finds companies actively hiring for the pain point (`boards.greenhouse.io`, `jobs.lever.co`, career postings).
   - **Social Bio & Niche Directory Scraper:** Extracts emails & company domains directly from public Instagram, X, and Skool community profiles.
2. **Pre-Flight Zero-Bounce & RFC 7505 Null MX Shield (`core/lead_replenisher.py`, `core/safe_mailer.py`):** Verifies live DNS MX records and rejects Null MX (`.`) and invalid hosts before queuing; hard bounces are permanently added to `suppression_list`.
3. **Multi-Inbox Pool & Autonomous HealthGate (`core/account_pool.py`):**
   - **28-Day New Domain Ramp:** Days 1–7: `0` cold (pure warmup) → Days 8–14: `12/day` → Days 15–21: `22/day` → Days 22–28+: `30–35/day`.
   - **14-Day Aged Domain Ramp:** Days 1–3: `10/day` → Days 4–7: `20/day` → Days 8–10: `26/day` → Days 11–14+: `30–35/day`.
   - **No Warmup:** Immediate `30–35/day`.
   - **Self-Healing:** Critical bounce/block thresholds move an inbox into a 24-hour peer warmup rest (`cooldown_until`) and automatically restore it to active cold sending once the timer elapses.
4. **$0 Peer-to-Peer Warmup Engine (`core/peer_warmup_engine.py`, `core/imap_poller.py`):** Sends natural spintax threads across your pool, rescues misplaced peer emails from `[Gmail]/Spam` back to `INBOX`, marks them Read (`\Seen`), Stars them (`\Flagged`), and guarantees replies for new Days 1–7 inboxes.
5. **2.5-Minute IMAP Listener & AI Closer (`core/imap_poller.py`, `core/reply_agent.py`):** Cancels follow-ups immediately on reply, classifies intent, handles objections, and pitches your `CALCOM_LINK`.
6. **Real-Time Alerts (`core/notifier.py`):** Pushes digests, reply alerts, and system wake notices to **Telegram**, **Discord**, **ntfy.sh**, or **Email**, separating autonomous self-healing from true credential alerts.
7. **SecondBrainOS Feedback Loop (`core/feedback_loop.py`) & 24/7 Keep-Alive (`core/power_manager.py`):** Evolves copy insights every 20h and prevents Windows Modern Standby sleep when running locally on AC power.

---

## 🚀 Quick Start (60 Seconds)

### 1. Clone & Start
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
python -m venv .venv
source .venv/bin/activate  # On Windows: .\.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

### 2. Open the Antigravity-Style Chat Workspace
* Open **`http://localhost:8000/chat`** in your browser:
  1. Click **🧠 API Key** in the top bar → pick your provider (**Groq**, **GLM**, **Gemini**, **OpenRouter**, or **Ollama**) and paste your key.
  2. Click **🌐 Connect Domains** → paste 1 to 100+ `email,password` lines (or upload `.csv`), pick **28-day**, **14-day**, or **0-day** warmup, and set max send limit (**30–35/day**).
  3. Chat with the **Targeting Strategist** until you both agree on your target customer, then confirm in plain English (*"go ahead"*) to start targeting.
* **Dashboard, Follow-Ups, CRM & Demo Simulator:** `http://localhost:8000`, `http://localhost:8000/followups`, `http://localhost:8000/crm`, and `http://localhost:8000/demo`
* **Terminal CLI Chat (No Browser Needed):**
  ```bash
  python chat.py
  ```

---

## ☁️ Run 24/7 Without Your Laptop (Oracle Cloud 24 GB Free Tier / Linux VPS)

OutboundOS uses ~150–400 MB of RAM and runs cleanly on **Oracle Cloud Ampere A1 (ARM64, 24 GB Free RAM)** and **x86_64** Ubuntu/Debian servers.

### Option 1: One-Command `systemd` Service (Recommended)
```bash
git clone https://github.com/ansh1325/OutboundOS.git
cd OutboundOS
bash deploy/install_vps.sh
```
Registers `outboundos.service` with `Restart=always` so it survives reboots and runs 24/7.

### Option 2: Docker Compose
```bash
cp .env.example .env
docker compose up -d --build
```
> **Cloud Port Note:** OutboundOS sends via SMTP ports **`587` (STARTTLS)** / **`465` (SSL)** and listens on IMAP **`993`**. Ensure your VPS firewall/Security List allows outbound `587`, `465`, and `993` (and inbound `8000` for `/chat` and `/`).

---

## 📂 Project Structure

```
├── app.py                      # FastAPI server, /chat, dashboard & REST APIs
├── chat.py                     # Interactive Terminal CLI Targeting Strategist
├── config.py                   # Pydantic environment configuration
├── database.py                 # SQLite local CRM database (WAL mode)
├── requirements.txt            # Python dependencies
├── .env.example                # Environment configuration template
├── Dockerfile                  # Multi-arch container (ARM64 + x86_64)
├── docker-compose.yml          # Persistent 24/7 Docker setup
├── deploy/
│   └── install_vps.sh          # One-command Ubuntu/Oracle Cloud systemd installer
├── templates/
│   ├── chat.html               # ChatGPT-style /chat UI + API Key & Domain Modals
│   ├── dashboard.html          # Mission Control Dashboard
│   ├── followups.html          # Active 5-touch sequences & replies view
│   ├── crm.html                # Unified CRM Kanban, Lead Drawer & Hunter Domain Enricher
│   └── demo_walkthrough.html   # Interactive /demo missed-call & photo-intake simulator
├── core/
│   ├── targeting_chat.py       # Conversational ICP strategist & chat launcher
│   ├── domain_onboarder.py     # Bulk 1-100+ domain importer, warmup math & .env setup
│   ├── nominative_enricher.py  # Catch-all-safe corporate email permutation & SMTP verifier
│   ├── hunter_engine.py        # Domain DNS/MX/SPF/DMARC audit & confidence scorer
│   ├── crm_engine.py           # Pipeline stages, lead drawer, notes & Hunter queue bridge
│   ├── account_pool.py         # Multi-inbox rotation, 14d/28d ramp & HealthGate
│   ├── auto_scheduler.py       # 24/7 autonomous daemon, boot catch-up & DB backups
│   ├── safe_mailer.py          # SMTP dispatcher, pacing & bounce suppression
│   ├── imap_poller.py          # 2.5-min inbox listener, DSN bounce, Calendly & Sent Mail sync
│   ├── peer_warmup_engine.py   # $0 P2P warmup mesh & deliverability sweeper
│   ├── reply_agent.py          # AI inbound sentiment, opt-out shield & AE closer
│   ├── human_followup_tracker.py # 5-touch spaced Telegram reminders for 1-on-1 handoffs
│   ├── prospect_actions.py     # Micro-tasks & site intake preview helpers
│   ├── ae_deal_room.py         # AE objection counter-playbooks & pre-call deal briefs
│   ├── sales_qa_gate.py        # VP of Sales pre-send copy, spam & hallucination QA gate
│   ├── revops_intel.py         # CRO pipeline funnel, step attribution & tiering API
│   ├── sequence_manager.py     # 5-touch cadence engine & just-in-time follow-ups
│   ├── reactivation_agent.py   # 7-day ghosted lead one-shot reactivation engine
│   ├── lead_replenisher.py     # Lead scraper, priority scoring & DNS MX / Null MX shield
│   ├── timezone_helper.py      # Prospect timezone & 30+ industry peak windows
│   ├── feedback_loop.py        # SecondBrainOS self-improvement loop (anti-hallucination)
│   ├── power_manager.py        # Windows Modern Standby keep-alive (no-op on Linux)
│   ├── clean_copywriter.py     # Dynamic plain-text sequence generator
│   └── notifier.py             # Telegram, Discord, ntfy.sh & Email alerts
└── scrapers/
    ├── lead_discovery.py       # DuckDuckGo & OpenStreetMap lead discovery
    ├── intent_hunter.py        # High-intent hiring/career signal hunter
    └── social_bio_hunter.py    # Public Instagram / X / Skool bio email & domain extractor
```

---

## 🛡️ License
MIT License. Built for developers, technical founders, and agency operators who refuse to pay $100+/month for cold email infrastructure.
