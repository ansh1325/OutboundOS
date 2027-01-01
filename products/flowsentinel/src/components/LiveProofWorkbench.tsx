"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { FunnelDiagnosticResult } from "@/lib/sentinel/analyze-funnel";

const SAMPLE_PROOFS: Record<string, FunnelDiagnosticResult> = {
  "saas-pricing": {
    targetUrl: "https://example-saas.com/pricing",
    finalUrl: "https://example-saas.com/pricing",
    companyName: "Sample SaaS Demo",
    status: "degraded",
    httpCode: 200,
    latencyMs: 642,
    tlsValid: true,
    tlsDaysRemaining: 74,
    formsDetected: 1,
    formsInspectable: 1,
    bookingWidgets: ["Cal.com"],
    checkoutSignals: ["Stripe Checkout"],
    trackingTags: ["GA4 / GTM"],
    hasMobileViewport: true,
    dnsAuth: {
      domain: "example-saas.com",
      hasMx: true,
      mxRecords: ["aspmx.l.google.com"],
      hasSpf: true,
      hasDmarc: false,
      summary: "Missing DMARC on example-saas.com",
    },
    findings: [
      {
        severity: "ok",
        category: "http",
        title: "Landing page reachable (HTTP 200 in 642ms)",
        detail: "Primary conversion endpoint responded normally.",
      },
      {
        severity: "ok",
        category: "checkout",
        title: "Payment / checkout runtime: Stripe Checkout",
        detail: "Live payment integration markers verified on page.",
      },
      {
        severity: "warning",
        category: "dns",
        title: "Missing DMARC on example-saas.com",
        detail: "Automated lead receipts and quote notifications sent from your domain risk hitting spam without SPF + DMARC.",
      },
    ],
    summaryText: "1 issue(s) flagged (Missing DMARC on example-saas.com).",
  },
  "dtc-store": {
    targetUrl: "https://sample-roasters.shop",
    finalUrl: "https://sample-roasters.shop",
    companyName: "Sample Roasters",
    status: "healthy",
    httpCode: 200,
    latencyMs: 418,
    tlsValid: true,
    tlsDaysRemaining: 89,
    formsDetected: 2,
    formsInspectable: 2,
    bookingWidgets: [],
    checkoutSignals: ["Shopify Cart"],
    trackingTags: ["GA4 / GTM", "Meta Pixel"],
    hasMobileViewport: true,
    dnsAuth: {
      domain: "sample-roasters.shop",
      hasMx: true,
      mxRecords: ["mx1.improvmx.com"],
      hasSpf: true,
      hasDmarc: true,
      summary: "Verified MX + SPF + DMARC on sample-roasters.shop",
    },
    findings: [
      {
        severity: "ok",
        category: "http",
        title: "Landing page reachable (HTTP 200 in 418ms)",
        detail: "Primary conversion endpoint responded normally.",
      },
      {
        severity: "ok",
        category: "checkout",
        title: "Payment / checkout runtime: Shopify Cart",
        detail: "Live payment integration markers verified on page.",
      },
      {
        severity: "ok",
        category: "dns",
        title: "Verified MX + SPF + DMARC on sample-roasters.shop",
        detail: "Email notification authentication records verified.",
      },
    ],
    summaryText: "All conversion signals healthy (418ms, 2 form(s), Verified MX + SPF + DMARC).",
  },
};

export function LiveProofWorkbench({ initialUrl = "" }: { initialUrl?: string }) {
  const [urlInput, setUrlInput] = useState(initialUrl || "");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [copiedLink, setCopiedLink] = useState(false);
  const [result, setResult] = useState<FunnelDiagnosticResult>(SAMPLE_PROOFS["saas-pricing"]);
  const [isSample, setIsSample] = useState(!initialUrl);
  const abortRef = useRef<AbortController | null>(null);

  async function runScan(target: string) {
    const clean = target.trim();
    if (!clean) {
      setErrorMsg("Enter a public URL or domain first (e.g. https://yourdomain.com/pricing).");
      return;
    }
    if (abortRef.current) {
      abortRef.current.abort();
    }
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setErrorMsg("");
    try {
      const resp = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: clean }),
        signal: ctrl.signal,
      });
      const data = (await resp.json()) as { ok?: boolean; result?: FunnelDiagnosticResult; error?: string };
      if (ctrl.signal.aborted) return;
      if (!resp.ok || !data.result) {
        setErrorMsg(data.error || "Unable to inspect that URL right now.");
      } else {
        setResult(data.result);
        setIsSample(false);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setErrorMsg("Network timeout while reaching target URL.");
    } finally {
      if (abortRef.current === ctrl) {
        setLoading(false);
      }
    }
  }

  useEffect(() => {
    if (initialUrl) {
      void runScan(initialUrl);
    }
    return () => abortRef.current?.abort();
  }, [initialUrl]);

  const badgeClass =
    result.status === "healthy"
      ? "bg-emerald-50 text-emerald-800 border-emerald-200"
      : result.status === "degraded"
        ? "bg-amber-50 text-amber-900 border-amber-200"
        : "bg-rose-50 text-rose-900 border-rose-200";

  return (
    <div id="proof" className="bg-white border border-slate-200 rounded-2xl shadow-sm p-6 sm:p-8 space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xl font-extrabold text-slate-900">Run a Live Conversion-Flow Check (No Signup Needed)</h2>
          <p className="text-sm text-slate-600 mt-0.5">
            Inspect any landing page, checkout page, or booking URL in under 20 seconds.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs">
          <span className="text-slate-600 font-semibold">Sample workbenches:</span>
          <button
            type="button"
            aria-pressed={isSample && result.companyName === SAMPLE_PROOFS["saas-pricing"].companyName}
            onClick={() => {
              abortRef.current?.abort();
              setLoading(false);
              setResult(SAMPLE_PROOFS["saas-pricing"]);
              setIsSample(true);
              setErrorMsg("");
            }}
            className="px-2.5 py-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-800 hover:bg-slate-100 font-semibold"
          >
            SaaS Pricing Flow
          </button>
          <button
            type="button"
            aria-pressed={isSample && result.companyName === SAMPLE_PROOFS["dtc-store"].companyName}
            onClick={() => {
              abortRef.current?.abort();
              setLoading(false);
              setResult(SAMPLE_PROOFS["dtc-store"]);
              setIsSample(true);
              setErrorMsg("");
            }}
            className="px-2.5 py-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-800 hover:bg-slate-100 font-semibold"
          >
            Shopify Storefront
          </button>
        </div>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void runScan(urlInput);
        }}
        className="flex flex-col sm:flex-row gap-3"
      >
        <label htmlFor="scanUrlInput" className="sr-only">
          Website or conversion page URL
        </label>
        <input
          id="scanUrlInput"
          type="text"
          value={urlInput}
          onChange={(e) => setUrlInput(e.target.value)}
          placeholder="https://yourdomain.com/contact or /pricing"
          className="flex-1 rounded-xl border border-slate-300 bg-white px-4 py-3 text-sm text-slate-900 placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-blue-600"
        />
        <button
          type="submit"
          disabled={loading}
          className="px-6 py-3 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-bold text-sm transition"
        >
          {loading ? "Inspecting Flow..." : "Check Conversion Flow"}
        </button>
      </form>

      {errorMsg && (
        <div role="alert" className="p-3.5 rounded-xl border border-rose-200 bg-rose-50 text-sm text-rose-900 font-medium">
          {errorMsg}
        </div>
      )}

      <div className="border border-slate-200 rounded-xl bg-slate-50 p-4 sm:p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0 max-w-full">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-600">
              {isSample ? "Illustrative Sample Output" : "Live Target Diagnostic"}
            </div>
            <div className="text-base font-extrabold text-slate-900 mt-0.5 flex flex-wrap items-baseline gap-x-2">
              <span>{result.companyName}</span>
              <span className="font-mono text-xs font-medium text-slate-600 break-all">({result.finalUrl})</span>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className={`px-3 py-1 rounded-full border text-xs font-extrabold uppercase ${badgeClass}`}>
              {result.status} • HTTP {result.httpCode} • {result.latencyMs}ms
            </span>
            <button
              type="button"
              onClick={async () => {
                const targetShare = `${window.location.origin}/?url=${encodeURIComponent(result.targetUrl)}`;
                try {
                  if (navigator.clipboard?.writeText) {
                    await navigator.clipboard.writeText(targetShare);
                    setCopiedLink(true);
                    setTimeout(() => setCopiedLink(false), 2000);
                  } else {
                    setErrorMsg("Clipboard access unavailable in this browser context.");
                  }
                } catch {
                  setErrorMsg("Could not copy link — copy URL manually from browser bar.");
                }
              }}
              className="px-2.5 py-1 rounded-full border border-slate-300 bg-white hover:bg-slate-100 text-xs font-semibold text-slate-800"
            >
              {copiedLink ? "✓ Link Copied" : "Share Diagnostic"}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 text-xs">
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">HTML Forms</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.formsDetected} ({result.formsInspectable} active)
            </div>
          </div>
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">SSL / TLS Cert</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.tlsValid === false
                ? "Invalid"
                : result.tlsDaysRemaining !== null
                  ? `Valid (${result.tlsDaysRemaining}d)`
                  : result.tlsValid
                    ? "Valid"
                    : "HTTP / N/A"}
            </div>
          </div>
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">Booking Widgets</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.bookingWidgets.length > 0 ? result.bookingWidgets.join(", ") : "None detected"}
            </div>
          </div>
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">Checkout Scripts</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.checkoutSignals.length > 0 ? result.checkoutSignals.join(", ") : "None detected"}
            </div>
          </div>
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">Tracking Pixels</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.trackingTags.length > 0 ? result.trackingTags.join(", ") : "None detected"}
            </div>
          </div>
          <div className="bg-white border border-slate-200 rounded-lg p-3">
            <div className="text-slate-600">MX / SPF / DMARC</div>
            <div className="font-bold text-slate-900 text-sm mt-0.5">
              {result.dnsAuth.hasMx && result.dnsAuth.hasSpf && result.dnsAuth.hasDmarc
                ? "Verified"
                : result.dnsAuth.hasSpf || result.dnsAuth.hasDmarc
                  ? "Partial"
                  : "Needs attention"}
            </div>
            {result.dnsAuth.mxRecords.length > 0 && (
              <div className="font-mono text-[10px] text-slate-600 truncate mt-0.5">{result.dnsAuth.mxRecords[0]}</div>
            )}
          </div>
        </div>

        <ul className="space-y-2">
          {result.findings.map((f, idx) => {
            const pill =
              f.severity === "critical"
                ? "bg-rose-100 text-rose-900"
                : f.severity === "warning"
                  ? "bg-amber-100 text-amber-900"
                  : "bg-emerald-100 text-emerald-900";
            return (
              <li key={idx} className="bg-white border border-slate-200 rounded-lg p-3 text-sm flex items-start gap-3">
                <span className={`px-2 py-0.5 rounded text-[11px] font-bold uppercase shrink-0 mt-0.5 ${pill}`}>
                  {f.severity}
                </span>
                <div>
                  <div className="font-bold text-slate-900">{f.title}</div>
                  <div className="text-slate-600 text-xs mt-0.5">{f.detail}</div>
                </div>
              </li>
            );
          })}
        </ul>

        <div className="pt-2 flex flex-wrap items-center justify-between gap-3 border-t border-slate-200">
          <p className="text-xs text-slate-700">
            Want automatic 15-minute monitoring and instant Slack/Telegram alerts if any conversion path breaks?
          </p>
          <Link
            href="/login?mode=signup"
            className="px-4 py-2 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold transition"
          >
            Start Free 24/7 Monitor →
          </Link>
        </div>
      </div>
    </div>
  );
}
