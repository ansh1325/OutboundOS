import React from "react";
import Link from "next/link";
import { LiveProofWorkbench } from "@/components/LiveProofWorkbench";

export default async function HomePage({
  searchParams,
}: {
  searchParams: Promise<{ url?: string }>;
}) {
  const sp = await searchParams;
  const initialUrl = (sp.url || "").trim();

  return (
    <div className="space-y-16 py-10">
      <section className="max-w-6xl mx-auto px-4 sm:px-6 space-y-8">
        <div className="max-w-3xl space-y-4">
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-blue-50 border border-blue-200 text-xs font-bold text-blue-800">
            Zero Engineering Setup • Works On Any Public URL
          </div>
          <h1 className="text-3xl sm:text-5xl font-extrabold text-slate-950 tracking-tight leading-tight">
            Catch Broken Lead Forms, Dead Checkouts &amp; Failing Mail Auth Before Ad Spend Leaks Away
          </h1>
          <p className="text-base sm:text-lg text-slate-700 leading-relaxed">
            Basic 200 OK ping tools keep saying your site is up even when a broken form action, missing Calendly widget, expiring SSL cert, or missing DMARC record stops incoming leads cold. Run a live diagnostic below right now with zero signup.
          </p>
        </div>

        <LiveProofWorkbench initialUrl={initialUrl} />
      </section>

      <section className="max-w-6xl mx-auto px-4 sm:px-6 grid grid-cols-1 md:grid-cols-3 gap-6">
        <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-2">
          <div className="text-xs font-extrabold uppercase tracking-wider text-blue-700">1. Paste Any Conversion URL</div>
          <h3 className="text-lg font-extrabold text-slate-900">Lead Forms, Pricing &amp; Checkouts</h3>
          <p className="text-sm text-slate-600 leading-relaxed">
            Verify live HTTP status, page latency, SSL expiration, submit controls, booking embeds, Stripe/Shopify tags, and MX/SPF/DMARC without installing agents.
          </p>
        </div>
        <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-2">
          <div className="text-xs font-extrabold uppercase tracking-wider text-blue-700">2. Self-Serve 24/7 Guards</div>
          <h3 className="text-lg font-extrabold text-slate-900">Automated Scheduled Runs</h3>
          <p className="text-sm text-slate-600 leading-relaxed">
            Every monitor writes to a tamper-evident check ledger and tests on fixed 5-to-15 minute cadences with zero per-test-run metering surprises.
          </p>
        </div>
        <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-2">
          <div className="text-xs font-extrabold uppercase tracking-wider text-blue-700">3. Instant Alerts &amp; CI Hooks</div>
          <h3 className="text-lg font-extrabold text-slate-900">Slack, Telegram, Email &amp; Actions</h3>
          <p className="text-sm text-slate-600 leading-relaxed">
            Get notified the minute a deploy breaks your capture flow — or drop our GitHub Action straight into CI to block broken releases automatically.
          </p>
        </div>
      </section>

      <section id="pricing" className="max-w-6xl mx-auto px-4 sm:px-6 space-y-6">
        <div className="max-w-2xl">
          <h2 className="text-2xl sm:text-3xl font-extrabold text-slate-950">Simple Flat Pricing — Zero Per-Run Surprises</h2>
          <p className="text-sm text-slate-600 mt-1">
            Self-serve signup and instant workspace activation. Cancel anytime with zero contracts.
          </p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
          <div className="bg-white border border-slate-200 rounded-2xl p-6 flex flex-col justify-between space-y-6">
            <div className="space-y-3">
              <div className="font-bold text-slate-700 text-sm">Free Sandbox</div>
              <div className="text-3xl font-extrabold text-slate-950">$0<span className="text-sm font-normal text-slate-600">/mo</span></div>
              <ul className="space-y-2 text-sm text-slate-700">
                <li>• 1 monitored conversion URL</li>
                <li>• Unlimited on-demand public scans</li>
                <li>• Daily automated check + status link</li>
              </ul>
            </div>
            <Link href="/login?mode=signup" className="block text-center py-2.5 rounded-xl border border-slate-300 font-bold text-sm text-slate-900 hover:bg-slate-50">
              Start Free Monitor
            </Link>
          </div>

          <div className="bg-white border-2 border-blue-700 rounded-2xl p-6 flex flex-col justify-between space-y-6 shadow-sm">
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <span className="font-bold text-blue-700 text-sm">Starter Guard</span>
                <span className="text-[11px] font-bold uppercase px-2 py-0.5 rounded bg-blue-50 text-blue-800">Most Popular</span>
              </div>
              <div className="text-3xl font-extrabold text-slate-950">$39<span className="text-sm font-normal text-slate-600">/mo</span></div>
              <ul className="space-y-2 text-sm text-slate-700">
                <li>• 10 conversion flows (forms, checkouts, booking)</li>
                <li>• 15-minute automated monitoring cadence</li>
                <li>• Unlimited Slack, Telegram, Discord &amp; email alerts</li>
                <li>• GitHub Action post-deploy smoke checks</li>
              </ul>
            </div>
            <Link href="/login?mode=signup&plan=starter" className="block text-center py-2.5 rounded-xl bg-blue-700 hover:bg-blue-800 font-bold text-sm text-white">
              Activate Starter Self-Serve →
            </Link>
          </div>

          <div className="bg-white border border-slate-200 rounded-2xl p-6 flex flex-col justify-between space-y-6">
            <div className="space-y-3">
              <div className="font-bold text-slate-700 text-sm">Growth &amp; Agency</div>
              <div className="text-3xl font-extrabold text-slate-950">$79<span className="text-sm font-normal text-slate-600">/mo</span></div>
              <ul className="space-y-2 text-sm text-slate-700">
                <li>• 40 client or multi-brand conversion endpoints</li>
                <li>• 5-minute high-frequency check interval</li>
                <li>• White-label public reports (removes FlowSentinel badge)</li>
              </ul>
            </div>
            <Link href="/login?mode=signup&plan=growth" className="block text-center py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 font-bold text-sm text-white">
              Activate Growth Plan →
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}
