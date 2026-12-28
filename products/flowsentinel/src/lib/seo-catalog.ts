export interface SeoPageSpec {
  slug: string;
  section: "tools" | "compare" | "for";
  title: string;
  h1: string;
  subtitle: string;
  bullets: string[];
  comparisonRows?: Array<{ metric: string; incumbent: string; flowsentinel: string }>;
}

export const SEO_PAGES: SeoPageSpec[] = [
  {
    slug: "contact-form-checker",
    section: "tools",
    title: "Free Contact Form & Lead-Capture Checker",
    h1: "Check Whether Your Lead Forms & Booking Widgets Actually Work",
    subtitle:
      "Standard 200 OK ping tools miss broken submit targets, expired Calendly embeds, missing mobile viewports, and missing SPF/DMARC records that send lead receipts to spam.",
    bullets: [
      "Inspects HTML form actions, input bindings, and JS submit handlers cleanly without submitting fake spam.",
      "Detects Calendly, Cal.com, HubSpot, Typeform, and Stripe checkout runtimes on your page.",
      "Verifies live DNS MX, SPF, and DMARC so lead notification emails actually land in your team inbox.",
    ],
  },
  {
    slug: "shopify-checkout-health-check",
    section: "tools",
    title: "Shopify & DTC Checkout Funnel Health Check",
    h1: "Verify Checkout Scripts, Cart Endpoints, SSL & Tracking Pixels in 20 Seconds",
    subtitle:
      "When paid Meta or Google traffic hits a slow storefront, broken cart add-to-bag markup, or missing conversion pixel, you burn ad spend silently.",
    bullets: [
      "Checks response latency, TLS validity days, and HTTP redirect stability.",
      "Verifies Shopify cart/Stripe checkout tags plus GA4 / Meta Pixel presence.",
      "Monitors continuously and fires instant Slack, Telegram, or email alerts when status degrades.",
    ],
  },
  {
    slug: "spf-dmarc-form-delivery-audit",
    section: "tools",
    title: "Lead Receipt SPF & DMARC Email Auth Audit",
    h1: "Stop Website Lead Notifications & Order Receipts From Landing in Spam",
    subtitle:
      "Even if your contact form submits cleanly, missing SPF or DMARC records cause Gmail and Outlook to drop inbound customer inquiries silently.",
    bullets: [
      "Checks live DNS MX, TXT v=spf1, and _dmarc records in under 3 seconds.",
      "Pairs email delivery verification with landing-page uptime & form health.",
      "Zero engineer scripting required — runs continuously on schedule.",
    ],
  },
  {
    slug: "datadog-synthetics-alternative",
    section: "compare",
    title: "Flat-Rate Datadog Synthetics Alternative for SMB & SaaS",
    h1: "Conversion Monitoring Without Per-Test-Run Surprise Bills",
    subtitle:
      "Datadog Synthetics ties pricing to per-run volume and global checkpoints. FlowSentinel gives startups, agencies, and e-commerce stores predictable flat-rate funnel protection.",
    bullets: [
      "$39/mo flat Starter tier covers 10 conversion endpoints with unlimited alerts.",
      "Zero complex browser-test DSL or agent maintenance — paste a URL in 20 seconds.",
      "Combines HTTP + TLS + Form/Checkout DOM + SPF/DMARC checks in one flat monitor.",
    ],
    comparisonRows: [
      { metric: "Pricing model", incumbent: "Metered per-test-run & checkpoints", flowsentinel: "Flat $39-$79/mo per workspace" },
      { metric: "Setup time", incumbent: "Multi-step script & YAML pipeline", flowsentinel: "Paste URL -> live in 20 seconds" },
      { metric: "DNS SPF/DMARC mail audit", incumbent: "Requires separate tool/custom check", flowsentinel: "Included on every monitor" },
    ],
  },
  {
    slug: "pingdom-alternative",
    section: "compare",
    title: "Pingdom Alternative Focused on Revenue Flows",
    h1: "Replace Metered Uptime Sliders With Real Conversion-Flow Checks",
    subtitle:
      "Avoid splitting budgets between separate uptime and synthetic sliders when all you need to know is whether leads can still submit forms and pay.",
    bullets: [
      "No dual-slider surcharge between uptime and form inspection.",
      "Instant Telegram, Slack, Discord, Email, and custom JSON webhook alerts.",
      "Shareable public diagnostic report links for clients or team transparency.",
    ],
    comparisonRows: [
      { metric: "Pricing structure", incumbent: "Dual RUM + Synthetic metered sliders", flowsentinel: "Single flat tier ($0 / $39 / $79)" },
      { metric: "Lead-form & booking markup inspection", incumbent: "Higher-tier transaction scripting only", flowsentinel: "Built into default 20-second scan" },
      { metric: "Shareable client health reports", incumbent: "Limited/enterprise add-on", flowsentinel: "Public report link included free" },
    ],
  },
  {
    slug: "uptimerobot-alternative",
    section: "compare",
    title: "Beyond 200 OK Ping — UptimeRobot Upgrade for Conversions",
    h1: "HTTP 200 OK Doesn't Prove Your Checkout or Lead Form Works",
    subtitle:
      "Servers routinely return 200 OK even when Calendly scripts vanish, SSL certs approach expiration, or a broken form action traps customer inquiries.",
    bullets: [
      "Verifies form inputs, payment scripts, mobile viewport tags, and DNS mail auth — not just ping.",
      "Flags slow (>3,000ms) document latency before paid click bounce rates spike.",
      "Drop-in GitHub Action triggers automatic smoke tests after every production deploy.",
    ],
    comparisonRows: [
      { metric: "What is checked", incumbent: "HTTP ping / keyword match", flowsentinel: "HTTP + TLS + Forms + Booking/Checkout + SPF/DMARC" },
      { metric: "Deploy verification", incumbent: "Manual / polling only", flowsentinel: "GitHub Action post-deploy webhook included" },
      { metric: "Self-serve upgrade", incumbent: "Seat/monitor bundles", flowsentinel: "Instant 1-click self-serve plans" },
    ],
  },
  {
    slug: "saas-founders",
    section: "for",
    title: "FlowSentinel for SaaS Founders",
    h1: "Protect Signup, Demo & Stripe Checkout Pages After Every Push",
    subtitle:
      "A broken pricing-page CTA or misconfigured webhook email costs indie and seed-stage SaaS founders days of lost MRR before anyone files a support ticket.",
    bullets: [
      "Verify live Stripe/Dodo/PayPal & booking widgets on pricing and demo routes.",
      "Connect our free GitHub Action so CI automatically tests production URLs after each merge.",
      "Pay $39/mo flat with instant zero-call self-serve onboarding.",
    ],
  },
  {
    slug: "shopify-dtc-brands",
    section: "for",
    title: "FlowSentinel for Shopify & DTC Storefronts",
    h1: "Never Send Paid Meta or Google Clicks Into a Broken Storefront",
    subtitle:
      "Protect your highest-ROAS landing pages and cart routes with automated checks covering page latency, Shopify scripts, Meta Pixel, GA4, and SSL health.",
    bullets: [
      "Monitors storefront URLs on 5-to-15 minute intervals around the clock.",
      "Instant Telegram & Slack notifications when latency spikes or scripts disappear.",
      "Zero store login permissions needed — monitors public storefront URLs directly.",
    ],
  },
  {
    slug: "digital-agencies",
    section: "for",
    title: "FlowSentinel for Web & Performance Agencies",
    h1: "Catch Broken Client Contact Forms Before Your Client Calls You",
    subtitle:
      "When you run Google/Meta ads for 10+ client sites, one broken WordPress contact plugin or DNS change ruins campaign ROI overnight.",
    bullets: [
      "Monitor up to 40 client landing pages on the flat $79/mo Growth plan.",
      "Send clean shareable diagnostic links (/report/slug) on client check-ins.",
      "Zero per-seat markup — scale client monitors without unpredictable fees.",
    ],
  },
];

export function findSeoPage(section: "tools" | "compare" | "for", slug: string): SeoPageSpec | undefined {
  return SEO_PAGES.find((p) => p.section === section && p.slug === slug);
}
