import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "CI/CD GitHub Action & CMS Integrations",
  description: "Trigger post-deploy FlowSentinel conversion checks directly from GitHub Actions, WordPress, or Shopify webhooks.",
};

export default function IntegrationsPage() {
  const ghSnippet = `- name: FlowSentinel Post-Deploy Smoke Check
  run: |
    curl -fsS -X POST https://your-flowsentinel-app.example/api/scan \\
      -H "Content-Type: application/json" \\
      -d '{"url": "https://yourproductionsite.com/pricing"}'`;

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-10 space-y-8">
      <div className="space-y-2">
        <h1 className="text-3xl font-extrabold text-slate-950">Deploy Smoke Tests &amp; Webhook Integrations</h1>
        <p className="text-slate-700">
          Run conversion-flow checks automatically after every deployment via GitHub Actions or attach instant Slack, Telegram, and Discord alerts.
        </p>
      </div>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
        <h2 className="text-lg font-extrabold text-slate-900">GitHub Actions Post-Deploy Check</h2>
        <pre
          tabIndex={0}
          aria-label="GitHub Actions workflow snippet"
          className="p-4 rounded-xl bg-slate-900 text-slate-100 text-xs overflow-x-auto focus:outline-none focus:ring-2 focus:ring-blue-500"
        >
          {ghSnippet}
        </pre>
      </section>

      <section className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
        <h2 className="text-lg font-extrabold text-slate-900">Free-Tier Status Attribution</h2>
        <p className="text-sm text-slate-700">
          Share your live check status via <code className="font-mono text-xs bg-slate-100 px-1.5 py-0.5 rounded">/report/[slug]</code> or add continuous monitoring in seconds.
        </p>
        <Link href="/dashboard" className="inline-block px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-bold">
          Open Workspace Dashboard →
        </Link>
      </section>
    </div>
  );
}
