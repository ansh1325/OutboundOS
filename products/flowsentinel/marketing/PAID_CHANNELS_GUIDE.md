# FlowSentinel — Paid Acquisition Channels Guide ($0 Spent Now; Reference Playbook)

**Target Guardrail:** Keep **CAC <= LTV / 4** (`Starter $39/mo` @ 6+ mo retention -> `$234+` LTV -> max `$58` CAC; `Growth $79/mo` -> max `$118` CAC).  
**Primary Funnel Rule:** Never send paid clicks to a generic marketing homepage. Route every ad directly into **`/?url=`** or **`/#proof`** (interactive `<20s` live scan) or high-intent comparison pages (`/compare/datadog-synthetics-alternative`, `/tools/contact-form-checker`).

---

## 1. Exact-Match Google Search (Highest Intent)
- **Exact-Match Keywords:**
  - `[datadog synthetics alternative]`
  - `[pingdom synthetic monitoring pricing]`
  - `[website contact form not working checker]`
  - `[checkout flow monitoring tool]`
  - `[monitor calendly embed uptime]`
- **Mandatory Negative Keywords:** `free open source github`, `tutorial`, `salary`, `jobs`, `interview`, `grafana download`, `uptime robot login`.

## 2. LinkedIn ABM Document Ads (B2B Agencies & SaaS Ops)
- **Audience:** `Founder`, `Owner`, `Head of Growth`, `VP Marketing`, `RevOps` at `10–200` headcount agencies & SaaS companies.
- **Creative Format:** 5-slide PDF / Document carousel exported directly via `npm run export:slides` (`marketing/creatives/slides/slide-1.png..slide-5.png`) showing real hidden conversion failures (HTTP 200 OK while Calendly/form/DMARC breaks).
- **Retargeting CTA:** Send visitors who clicked `/#proof` back into **Starter ($39/mo — 10 flows)** or **Growth ($79/mo — 40 client flows)**.

## 3. Meta / IG Reels Paid Boost (Only After Organic Comment-to-DM Winners)
- Never boost cold untested Reels. Take only organic Reels hitting **>3% comment-to-DM conversion** (`"Comment CHECK"`) and run $10–$20/day Lookalike retargeting to Shopify/DTC and local agency owners.

## 4. Reddit Promoted Posts
- Restrict strictly to `r/SaaS`, `r/shopify`, `r/digital_marketing`, `r/devops` featuring plain-text technical breakdown titles matching our organic teardowns (`"Why 200 OK ping tools missed a broken Stripe button for 6 days"`).
