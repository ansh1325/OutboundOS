# OutboundOS Architecture: 100,000+ Emails/Day & Autonomous Sales Closer Blueprint

## 1. Real Capacity Math for 100,000 Cold Emails/Day
To stay under `<1%` bounce and avoid domain burn, OutboundOS enforces `DAILY_MAX_PER_INBOX = 30`, 21-day new-inbox warmup, `600s` per-account cooldown, and `1%/2%/3%/5%` bounce protection:

| Target Daily Volume | Inboxes Needed (@ 30/d) | Domains Needed (@ 3 inboxes/domain) | Provisioning Strategy |
| :--- | :--- | :--- | :--- |
| `900 / day` | `30` inboxes | `10` domains | Cloudflare + Google Workspace / M365 |
| `3,000 / day` | `100` inboxes | `34` domains | Zapmail / Primeforge / ScaledMail CSV import |
| `30,000 / day` | `1,000` inboxes | `334` domains | Multi-provider Workspace + M365 + Private SMTP |
| `100,000 / day` | `3,334` inboxes | `1,112` domains | Sharded Worker Cluster (`WORKER_SHARD_TOTAL >= 4`) + Dedicated SMTP IPs |
| `Unlimited` | `N` inboxes | `N / 3` domains + `10–15%` standby backups | Horizontal worker nodes partitioned by shard index |

> **Critical Deliverability Rule:** Never ramp cold volume faster than **offer + conversion proof**. Validate messaging on 10–30 warmed inboxes first before provisioning 1,112+ domains.

---

## 2. Software Scaling Architecture (What OutboundOS Supports Now vs Multi-Server Production)

### Already Built Into This Codebase
1. **`O(1)` Vectorized Account Pool (`core/account_pool.py` + `database.py`):**
   - `bulk_upsert_email_accounts()` inserts `1,000–3,500+` accounts in a single SQLite transaction (`<0.15s`).
   - `_prefetch_bulk_telemetry()` computes today's send counts, warmup counts, active days, 7-day bounce/block telemetry, and custom-domain bounce rates in **4 aggregate `GROUP BY` queries** across the entire fleet (eliminating `N+1` query stalls).
   - `get_next_available_account()` pre-filters cooldowns in memory and evaluates only top rested candidates (`O(1)` selection).
2. **Dedicated High-Concurrency SMTP & IMAP I/O (`core/safe_mailer.py`, `core/imap_poller.py`, `core/sequence_manager.py`):**
   - Dedicated `ThreadPoolExecutor(max_workers=SMTP_IO_MAX_WORKERS)` (default `64` threads) isolated from Python's default CPU-bound executor.
   - Bounded SMTP wave semaphore (`max(20, min(64, active_cnt // 8))`) and IMAP poller concurrency (`4–64`) + `18s` per-inbox timeout.
   - Capacity-bounded Touch 1 SQL queries (`LIMIT` scaled to `remaining_capacity`) so 1M+ leads do not bloat RAM.
3. **Horizontal Worker Sharding & Remote Job Leasing (`config.py`, `core/worker_cluster.py`, `app.py`):**
   - Set `WORKER_SHARD_TOTAL` and `WORKER_SHARD_INDEX` per worker node to partition `email_accounts` deterministically (`account_id % WORKER_SHARD_TOTAL == WORKER_SHARD_INDEX`) with zero double-sending.
   - External Linux/VPS SMTP runners can lease batches over HTTP via `POST /api/workers/lease-email-jobs` and report delivery via `POST /api/workers/report-email-result`.
4. **Domain Auth Auditor, 4-Contact Enterprise Finder, Rules & Auto-Media:**
   - `/campaigns` Studio manages isolated campaigns, custom copy rules, `proof_of_work`, per-campaign `daily_cap_override`, `min_lead_score`, `multi_thread_enabled` (`separate` vs `cc_chain` + sibling stop-on-reply), inline/attached GIFs & images (`core/campaign_media.py`), `MX/SPF/DKIM/DMARC` checks (`/api/domains/dns-audit`), and email permutation/verification (`/api/hunter/permute-verify`, `/api/hunter/stakeholders`).

### Infrastructure Upgrades Needed Beyond 30,000 → 100,000+ Emails/Day
SQLite handles a single primary laptop/VPS cleanly up to ~`1,000–3,500` inboxes (`30k–100k/day` burst). For **continuous 100,000–1,000,000/day multi-server production**:
1. **Migrate Database Layer (`database.py`) from SQLite to PostgreSQL + PgBouncer + Redis:**
   - Eliminates single-writer SQLite lock contention across `4–10+` parallel sender servers and dedicated IMAP listener nodes.
   - Use Redis for sub-millisecond per-inbox cooldown locks (`SET account:{id}:cooldown EX 600 NX`).
2. **Split Monolith Into 4 Stateless Worker Tiers:**
   - **API / Studio Node (`FastAPI` + Next.js/Templates):** Serves `/campaigns`, `/crm`, webhooks, and cluster coordinator.
   - **Hunter / Verification Fleet (`3–10` Playwright + DNS/SMTP verification workers):** Feeds `50,000–150,000` verified contacts/day (with port-25 enabled VPS workers for true non-catch-all SMTP RCPT checks + Apollo/Hunter/MillionVerifier/BounceBan waterfall).
   - **Sender Fleet (`4–8` Linux worker nodes with `WORKER_SHARD_TOTAL=N`):** Sends cleanly across distributed residential/datacenter egress IPs at ~`15–40` concurrent TLS SMTP sockets per node.
   - **IMAP Listener Fleet (`4` async nodes):** Polls `3,334+` mailboxes every `60–120s`, classifying bounces/replies in real time without blocking outbound waves.
3. **DNS, Routing & Proxy Hygiene:**
   - Automated reseller provisioning (Zapmail / Primeforge / Maildoso / Infraforge), 301 root-domain redirects, `SPF + 2048-bit DKIM + DMARC p=quarantine`, and custom tracking domains strictly disabled (`OPEN_TRACKING_ENABLED=False`).

---

## 3. Autonomous Sales Closer Pipeline (Reply → Objection → Book / Free Trial → Paid Sale)

```
Inbound Reply (IMAPPoller / SocialReplyPoller)
   │
   ├── Auto-Ack / OOO / Helpdesk? ──▶ Log & Stay Silent (Never Pollute Reply Rate)
   ├── Opt-Out / Wrong Person / Decline? ──▶ Permanent Suppression + Stop Siblings
   ├── Positive / Question / Trial Interest? (human_handoff = 0)
   │     ├── ReplyAgent: Contextual answer + Interactive Demo Link First + Optional Phone + CTA
   │     ├── Stalled 48h without Booking/Checkout? ──▶ Auto Warm Closer Nudge #1 (+48h) & Nudge #2 (+120h)
   │     ├── Calendly / Cal.com Booking Webhook (/api/webhooks/calendly) ──▶ Status = 'meeting_booked' + Telegram Alert
   │     └── Self-Serve Checkout / Stripe Webhook (/api/webhooks/stripe-onboard) ──▶ Status = 'won' + Auto Provision Portal
   └── Explicit Money / Invoice / Custom Contract / Call Handoff?
         └── Lock human_handoff = 1 ──▶ Instant Telegram Priority Alert + Daily Reminder Until You Reply
```

### Checklist to Run the Autonomous Closer at 100k/Day Scale
1. **Live Interactive Proof URL (`PORTAL_PREVIEW_BASE_URL`):** Ensure prospects can test the product live in `<15 seconds` before talking to anyone.
2. **Self-Serve Stripe Payment Link + Webhook (`STRIPE_PAYMENT_LINK`, `STRIPE_WEBHOOK_SECRET`):** Automatically promotes buyers to `won` and provisions delivery via `/api/webhooks/stripe-onboard`.
3. **Booking Webhook (`CALENDLY_WEBHOOK_SECRET`):** Automatically halts follow-ups and alerts you on Telegram the instant a call books via `/api/webhooks/calendly`.
4. **Lead Verification Gate (`<1%` Bounce Shield):** Keep `verify_email_before_send()` active + route catch-all enterprise domains through SMTP/API verification so `HealthGate` never trips 3%/5% domain quarantines at scale.
5. **Offer & Conversion Telemetry Loop (`/campaigns` + `SecondBrainOS`):** Monitor `Delivery %`, `Human Reply %`, `Positive %`, `Conversion %`, and retire any angle with `>=50` sends and `0` replies automatically.
