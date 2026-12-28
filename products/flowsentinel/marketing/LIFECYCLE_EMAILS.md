# FlowSentinel — Behavior-Triggered Lifecycle Conversion Emails

These 3 automated messages trigger purely from verified product actions (zero cold spam). Every message is plain-text friendly, direct, and requires zero human sales calls.

---

## Email 1: Immediately After Unauthenticated Free Scan (`/?url=...`)
**Subject:** your conversion check for {{domain}}
**Body:**
Hi {{first_name}},

Here is the live snapshot FlowSentinel just captured for {{target_url}}:
- HTTP & Speed: HTTP {{http_code}} in {{latency_ms}}ms
- Capture Signals: {{forms_detected}} form(s) | Booking/Checkout: {{widgets_summary}}
- Email Auth (MX/SPF/DMARC): {{dns_summary}}

Anything flagged yellow/red won't show up in standard uptime monitors because the server still replies HTTP 200 OK.

If you want 15-minute automated checks and an instant Slack/Telegram/email alert the minute a deploy breaks it, you can keep 1 flow monitored free forever or activate 10 flows in 30 seconds:
{{app_url}}/login?mode=signup

- FlowSentinel Alerts

---

## Email 2: Day +2 (If Account Created With 0 Alert Channels or 1 Monitor Idle)
**Subject:** alert routing for {{domain}}
**Body:**
Quick heads-up on {{domain}} — your monitor is active, but you haven't attached a Slack, Telegram, or email alert destination yet.

If {{target_url}} ever drops a form handler or loses an SSL/DMARC check after an update, you'll want the ping right away instead of discovering it days later in ad-spend reports.

Add any Slack webhook or email inside your workspace in ~20 seconds:
{{app_url}}/dashboard

---

## Email 3: Quota Limit Hit / Agency Multi-Site Trigger (`maxMonitors` reached)
**Subject:** monitoring your other landing pages
**Body:**
Looks like {{workspace_name}} just hit the 1-URL free monitor limit on {{domain}}.

Rather than paying Datadog/Pingdom per-test-run fees, Growth gives you **40 conversion endpoints on 5-minute checks + white-label client reports** for a flat $79/mo (or Starter $39/mo for 10 endpoints) — self-serve, cancel anytime:
{{app_url}}/dashboard
