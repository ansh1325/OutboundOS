import dns from "node:dns/promises";
import * as cheerio from "cheerio";
import { safeFetchHtml } from "./ssrf-fetch";

export interface DnsAuthSummary {
  domain: string;
  hasMx: boolean;
  mxRecords: string[];
  hasSpf: boolean;
  hasDmarc: boolean;
  summary: string;
}

export interface FunnelFinding {
  severity: "critical" | "warning" | "ok";
  category: "http" | "tls" | "form" | "booking" | "checkout" | "tracking" | "dns" | "performance";
  title: string;
  detail: string;
}

export interface FunnelDiagnosticResult {
  targetUrl: string;
  finalUrl: string;
  companyName: string;
  status: "healthy" | "degraded" | "failing";
  httpCode: number;
  latencyMs: number;
  tlsValid: boolean | null;
  tlsDaysRemaining: number | null;
  formsDetected: number;
  formsInspectable: number;
  bookingWidgets: string[];
  checkoutSignals: string[];
  trackingTags: string[];
  hasMobileViewport: boolean;
  dnsAuth: DnsAuthSummary;
  findings: FunnelFinding[];
  summaryText: string;
}

async function withTimeout<T>(promise: Promise<T>, ms: number, fallback: T): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  try {
    return await Promise.race([
      promise,
      new Promise<T>((resolve) => {
        timer = setTimeout(() => resolve(fallback), ms);
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export async function checkDomainDnsAuth(rawHost: string): Promise<DnsAuthSummary> {
  const domain = rawHost.replace(/^www\./i, "").toLowerCase();
  const [mxRes, txtRes, dmarcRes] = await Promise.all([
    withTimeout(dns.resolveMx(domain).catch(() => []), 2200, []),
    withTimeout(dns.resolveTxt(domain).catch(() => []), 2200, []),
    withTimeout(dns.resolveTxt(`_dmarc.${domain}`).catch(() => []), 2200, []),
  ]);

  const mxRecords = mxRes
    .slice()
    .sort((a, b) => a.priority - b.priority)
    .map((m) => m.exchange)
    .slice(0, 4);
  const txtStrings = txtRes.map((chunks) => chunks.join(""));
  const dmarcStrings = dmarcRes.map((chunks) => chunks.join(""));

  const hasSpf = txtStrings.some((t) => /v=spf1/i.test(t));
  const hasDmarc = dmarcStrings.some((t) => /v=dmarc1/i.test(t));
  const hasMx = mxRecords.length > 0;

  const missing: string[] = [];
  if (!hasMx) missing.push("MX");
  if (!hasSpf) missing.push("SPF");
  if (!hasDmarc) missing.push("DMARC");

  const summary =
    missing.length === 0
      ? `Verified MX + SPF + DMARC on ${domain}`
      : `Missing ${missing.join(" + ")} on ${domain}`;

  return { domain, hasMx, mxRecords, hasSpf, hasDmarc, summary };
}

export function deriveCompanyNameFromHtml(html: string, hostname: string): string {
  const $ = cheerio.load(html || "");
  const ogSite = ($('meta[property="og:site_name"]').attr("content") || "").trim();
  if (ogSite && ogSite.length >= 2 && ogSite.length <= 60) {
    return ogSite;
  }
  const title = ($("title").first().text() || "").trim();
  if (title) {
    const clean = title.split(/\s*(?:\||—|–|•|::)\s*/)[0].trim();
    if (clean.length >= 2 && clean.length <= 55) {
      return clean;
    }
  }
  const root = hostname.replace(/^www\./i, "").split(".")[0] || hostname;
  return root.charAt(0).toUpperCase() + root.slice(1);
}

export async function analyzeConversionFunnel(
  rawUrl: string,
  opts: { checkDnsAuth?: boolean; timeoutMs?: number } = {},
): Promise<FunnelDiagnosticResult> {
  const fetched = await safeFetchHtml(rawUrl, { timeoutMs: opts.timeoutMs ?? 6000 });
  const parsed = new URL(fetched.finalUrl);
  const $ = cheerio.load(fetched.html || "");
  const htmlLower = fetched.html.toLowerCase();
  const findings: FunnelFinding[] = [];

  if (fetched.statusCode >= 500 || fetched.statusCode === 404 || fetched.statusCode === 0) {
    findings.push({
      severity: "critical",
      category: "http",
      title: `Landing page returned HTTP ${fetched.statusCode}`,
      detail: "Visitors clicking ads or outreach links see an error page instead of your conversion funnel.",
    });
  } else if (fetched.statusCode >= 400) {
    findings.push({
      severity: "warning",
      category: "http",
      title: `Landing page returned HTTP ${fetched.statusCode}`,
      detail: "Access status should be HTTP 200 OK for reliable visitor conversions.",
    });
  } else {
    findings.push({
      severity: "ok",
      category: "http",
      title: `Landing page reachable (HTTP ${fetched.statusCode} in ${fetched.latencyMs}ms)`,
      detail: "Primary conversion endpoint responded normally.",
    });
  }

  if (fetched.latencyMs > 3000) {
    findings.push({
      severity: "warning",
      category: "performance",
      title: `Slow initial response (${fetched.latencyMs}ms)`,
      detail: "Time-to-first-document exceeded 3,000ms, increasing mobile drop-off.",
    });
  }

  if (fetched.tlsValid === false || (fetched.tlsDaysRemaining !== null && fetched.tlsDaysRemaining <= 7)) {
    findings.push({
      severity: "critical",
      category: "tls",
      title: fetched.tlsValid === false ? "Invalid TLS certificate" : `SSL expires in ${fetched.tlsDaysRemaining} days`,
      detail: "Browser security warnings block form submissions and Stripe checkouts immediately.",
    });
  }

  const forms = $("form");
  const formsDetected = forms.length;
  let formsInspectable = 0;
  let brokenFormActions = 0;

  forms.each((_, el) => {
    const action = ($(el).attr("action") || "").trim();
    const inputs = $(el).find("input, textarea, select").length;
    if (inputs > 0) formsInspectable += 1;
    if (action === "#" || action.toLowerCase().startsWith("javascript:")) {
      brokenFormActions += 1;
    }
  });

  if (brokenFormActions > 0) {
    findings.push({
      severity: "warning",
      category: "form",
      title: `${brokenFormActions} form(s) have placeholder or javascript: action targets`,
      detail: "Ensure JS submit handlers stay bound across deployments so submissions never silently fail.",
    });
  } else if (formsDetected > 0) {
    findings.push({
      severity: "ok",
      category: "form",
      title: `${formsDetected} HTML form(s) present (${formsInspectable} with active input fields)`,
      detail: "Form structure and submission markup detected on landing page.",
    });
  }

  const bookingWidgets: string[] = [];
  if (/(?:https?:\/\/|["'/])(?:[a-z0-9-]+\.)?calendly\.com\b/i.test(htmlLower)) bookingWidgets.push("Calendly");
  if (/(?:https?:\/\/|["'/])(?:app\.)?cal\.com\b/i.test(htmlLower)) bookingWidgets.push("Cal.com");
  if (htmlLower.includes("hubspot.com") || htmlLower.includes("hsforms.net")) bookingWidgets.push("HubSpot Forms");
  if (/(?:https?:\/\/|["'/])(?:[a-z0-9-]+\.)?typeform\.com\b/i.test(htmlLower)) bookingWidgets.push("Typeform");
  if (/(?:https?:\/\/|["'/])(?:[a-z0-9-]+\.)?acuityscheduling\.com\b/i.test(htmlLower)) bookingWidgets.push("Acuity");

  if (bookingWidgets.length > 0) {
    findings.push({
      severity: "ok",
      category: "booking",
      title: `Booking / capture widgets: ${bookingWidgets.join(", ")}`,
      detail: "External embed references detected cleanly in markup.",
    });
  }

  const checkoutSignals: string[] = [];
  if (htmlLower.includes("js.stripe.com") || htmlLower.includes("checkout.stripe.com")) checkoutSignals.push("Stripe Checkout");
  if (htmlLower.includes("cdn.shopify.com") || htmlLower.includes("/cart/add")) checkoutSignals.push("Shopify Cart");
  if (htmlLower.includes("dodopayments.com")) checkoutSignals.push("Dodo Payments");
  if (htmlLower.includes("paddle.com")) checkoutSignals.push("Paddle");
  if (htmlLower.includes("paypal.com/sdk")) checkoutSignals.push("PayPal");

  if (checkoutSignals.length > 0) {
    findings.push({
      severity: "ok",
      category: "checkout",
      title: `Payment / checkout runtime: ${checkoutSignals.join(", ")}`,
      detail: "Live payment integration markers verified on page.",
    });
  }

  if (formsDetected === 0 && bookingWidgets.length === 0 && checkoutSignals.length === 0) {
    findings.push({
      severity: "warning",
      category: "form",
      title: "No direct lead form, booking widget, or checkout script detected on entry HTML",
      detail: "If capture lives on /contact or /pricing, add that exact conversion URL to monitor directly.",
    });
  }

  const trackingTags: string[] = [];
  if (htmlLower.includes("gtag(") || htmlLower.includes("googletagmanager.com")) trackingTags.push("GA4 / GTM");
  if (htmlLower.includes("fbq(") || htmlLower.includes("connect.facebook.net")) trackingTags.push("Meta Pixel");
  if (htmlLower.includes("snap.licdn.com")) trackingTags.push("LinkedIn Insight");

  const hasMobileViewport = $('meta[name="viewport"]').length > 0;
  if (!hasMobileViewport) {
    findings.push({
      severity: "warning",
      category: "performance",
      title: "Missing mobile viewport meta tag",
      detail: "Mobile ad visitors may see broken horizontal zooming on forms.",
    });
  }

  const dnsAuth =
    opts.checkDnsAuth === false
      ? { domain: parsed.hostname, hasMx: true, mxRecords: [], hasSpf: true, hasDmarc: true, summary: "DNS check skipped" }
      : await (async () => {
          const primary = await checkDomainDnsAuth(parsed.hostname);
          const bare = parsed.hostname.replace(/^www\./i, "").toLowerCase();
          const parts = bare.split(".");
          if ((!primary.hasDmarc || !primary.hasSpf || !primary.hasMx) && parts.length > 2) {
            const orgDom = parts.slice(-2).join(".");
            const parent = await checkDomainDnsAuth(orgDom);
            return {
              domain: primary.domain,
              hasMx: primary.hasMx || parent.hasMx,
              mxRecords: primary.mxRecords.length ? primary.mxRecords : parent.mxRecords,
              hasSpf: primary.hasSpf || parent.hasSpf,
              hasDmarc: primary.hasDmarc || parent.hasDmarc,
              summary:
                (primary.hasMx || parent.hasMx) && (primary.hasSpf || parent.hasSpf) && (primary.hasDmarc || parent.hasDmarc)
                  ? `Verified MX + SPF + DMARC on ${bare} / ${orgDom}`
                  : primary.summary,
            };
          }
          return primary;
        })();

  if (!dnsAuth.hasSpf || !dnsAuth.hasDmarc) {
    findings.push({
      severity: "warning",
      category: "dns",
      title: dnsAuth.summary,
      detail: "Automated lead receipts and quote notifications sent from your domain risk hitting spam without SPF + DMARC.",
    });
  } else {
    findings.push({
      severity: "ok",
      category: "dns",
      title: dnsAuth.summary,
      detail: "Email notification authentication records verified.",
    });
  }

  const hasCritical = findings.some((f) => f.severity === "critical");
  const hasWarning = findings.some((f) => f.severity === "warning");
  const status: "healthy" | "degraded" | "failing" = hasCritical ? "failing" : hasWarning ? "degraded" : "healthy";
  const companyName = deriveCompanyNameFromHtml(fetched.html, parsed.hostname);

  const issueCount = findings.filter((f) => f.severity !== "ok").length;
  const summaryText =
    status === "healthy"
      ? `All conversion signals healthy (${fetched.latencyMs}ms, ${formsDetected} form(s), ${dnsAuth.summary}).`
      : `${issueCount} issue(s) flagged (${findings
          .filter((f) => f.severity !== "ok")
          .slice(0, 2)
          .map((f) => f.title)
          .join("; ")}).`;

  return {
    targetUrl: rawUrl,
    finalUrl: fetched.finalUrl,
    companyName,
    status,
    httpCode: fetched.statusCode,
    latencyMs: fetched.latencyMs,
    tlsValid: fetched.tlsValid,
    tlsDaysRemaining: fetched.tlsDaysRemaining,
    formsDetected,
    formsInspectable,
    bookingWidgets,
    checkoutSignals,
    trackingTags,
    hasMobileViewport,
    dnsAuth,
    findings,
    summaryText,
  };
}

export function buildFailingDiagnostic(rawUrl: string, err: unknown, latencyMs: number = 0): FunnelDiagnosticResult {
  const msg = err instanceof Error ? err.message : String(err || "Target endpoint unreachable");
  let host = rawUrl;
  try {
    host = new URL(rawUrl.startsWith("http") ? rawUrl : `https://${rawUrl}`).hostname;
  } catch {
    host = rawUrl;
  }
  const cleanHost = host.replace(/^www\./i, "");
  return {
    targetUrl: rawUrl,
    finalUrl: rawUrl,
    companyName: deriveCompanyNameFromHtml("", cleanHost),
    status: "failing",
    httpCode: 0,
    latencyMs,
    tlsValid: /cert|tls|ssl/i.test(msg) ? false : null,
    tlsDaysRemaining: null,
    formsDetected: 0,
    formsInspectable: 0,
    bookingWidgets: [],
    checkoutSignals: [],
    trackingTags: [],
    hasMobileViewport: false,
    dnsAuth: { domain: cleanHost, hasMx: false, mxRecords: [], hasSpf: false, hasDmarc: false, summary: "Skipped due to fetch failure" },
    findings: [
      {
        severity: "critical",
        category: "http",
        title: "Conversion endpoint unreachable or timed out",
        detail: msg.slice(0, 220),
      },
    ],
    summaryText: `Unreachable: ${msg.slice(0, 120)}`,
  };
}
