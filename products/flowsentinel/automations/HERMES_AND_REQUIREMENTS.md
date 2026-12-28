# Hermes Agent vs. Local Antigravity `/automation` Decision

## Local `$0` Antigravity Cron (`/automation`)
Best when your laptop stays online during scheduled windows: executes `send-verified-outreach.ts`, `publish-content.ts`, `crisis-signal-radar.ts`, and OutboundOS Multi-Channel Social queues cleanly at `$0/mo` with zero cloud hosting setup.

## Optional 24/7 Hermes Agent (Oracle Always Free ARM + OpenRouter)
Recommended once scaling beyond 1,000+ daily outreach or running 24/7 `"Comment CHECK"` interactive DM replies and multi-node social workers:
- **Compute:** Oracle Cloud Always Free ARM VM (`24 GB RAM`, `$0/mo`) or `$4–$5/mo` Linux VPS.
- **Model Gateway:** `OPENROUTER_API_KEY` (zero per-seat Anthropic/OpenAI lock-in).
- **Human Alert & Approval Loop:** `TELEGRAM_BOT_TOKEN` + `ADMIN_TELEGRAM_CHAT_ID` for pause/2FA alerts & quick approvals.
- **Remote Worker Mode:** Runs Playwright headless/headed social drivers & syncs leased batches against OutboundOS `/api/workers/*`.
