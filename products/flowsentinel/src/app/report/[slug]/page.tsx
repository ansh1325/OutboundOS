import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { desc, eq } from "drizzle-orm";
import { getDb } from "@/db";
import { checkRuns, monitors, workspaces } from "@/db/schema";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Live Conversion Flow Status Report",
};

export default async function PublicReportPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}) {
  const { slug } = await params;
  const db = await getDb();
  const rows = await db
    .select({
      monitor: monitors,
      whiteLabel: workspaces.whiteLabel,
    })
    .from(monitors)
    .innerJoin(workspaces, eq(monitors.workspaceId, workspaces.id))
    .where(eq(monitors.publicReportSlug, slug))
    .limit(1);

  const row = rows[0];
  if (!row) {
    notFound();
  }

  const recentRuns = await db
    .select()
    .from(checkRuns)
    .where(eq(checkRuns.monitorId, row.monitor.id))
    .orderBy(desc(checkRuns.checkedAt))
    .limit(10);

  const latest = recentRuns[0];
  let latestFindings: Array<{ severity: string; title: string; detail: string }> = [];
  let latestDns: { domain?: string; hasMx?: boolean; hasSpf?: boolean; hasDmarc?: boolean; summary?: string } = {};
  let latestWidgets: string[] = [];
  let latestCheckouts: string[] = [];
  if (latest) {
    try {
      latestFindings = JSON.parse(latest.findingsJson || "[]");
    } catch {
      latestFindings = [];
    }
    try {
      latestDns = JSON.parse(latest.dnsAuthJson || "{}");
    } catch {
      latestDns = {};
    }
    try {
      latestWidgets = JSON.parse(latest.bookingWidgetsJson || "[]");
    } catch {
      latestWidgets = [];
    }
    try {
      latestCheckouts = JSON.parse(latest.checkoutSignalsJson || "[]");
    } catch {
      latestCheckouts = [];
    }
  }

  function statusBadgeClasses(st: string): string {
    if (st === "healthy") return "border-emerald-300 bg-emerald-50 text-emerald-900";
    if (st === "degraded") return "border-amber-300 bg-amber-50 text-amber-900";
    if (st === "failing") return "border-rose-300 bg-rose-50 text-rose-900";
    return "border-slate-300 bg-slate-100 text-slate-900";
  }

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-10 space-y-6">
      <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-slate-600">
              Verified Conversion Flow Report
            </div>
            <h1 className="text-2xl font-extrabold text-slate-950 mt-1">{row.monitor.name}</h1>
            <div className="font-mono text-xs text-slate-600 break-all">{row.monitor.targetUrl}</div>
          </div>
          <span className={`px-3 py-1 rounded-full border text-xs font-extrabold uppercase ${statusBadgeClasses(row.monitor.lastStatus)}`}>
            {row.monitor.lastStatus} • {row.monitor.lastLatencyMs}ms
          </span>
        </div>
        <p className="text-sm text-slate-700">{row.monitor.lastSummary || "Initial monitoring telemetry pending."}</p>

        {latest && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-2 border-t border-slate-100 text-xs">
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
              <div className="text-slate-600">Booking / Lead Widgets</div>
              <div className="font-bold text-slate-900 mt-0.5">
                {latestWidgets.length > 0 ? latestWidgets.join(", ") : "None detected"}
              </div>
            </div>
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
              <div className="text-slate-600">Checkout Scripts</div>
              <div className="font-bold text-slate-900 mt-0.5">
                {latestCheckouts.length > 0 ? latestCheckouts.join(", ") : "None detected"}
              </div>
            </div>
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-3">
              <div className="text-slate-600">Domain Mail Auth</div>
              <div className="font-bold text-slate-900 mt-0.5">
                {latestDns.summary || (latestDns.hasSpf && latestDns.hasDmarc ? "Verified MX/SPF/DMARC" : "Checked")}
              </div>
            </div>
          </div>
        )}
      </div>

      {latestFindings.length > 0 && (
        <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
          <h2 className="text-base font-extrabold text-slate-900">Latest Diagnostic Findings</h2>
          <ul className="space-y-2">
            {latestFindings.map((f, idx) => {
              const pill =
                f.severity === "critical"
                  ? "bg-rose-100 text-rose-900"
                  : f.severity === "warning"
                    ? "bg-amber-100 text-amber-900"
                    : "bg-emerald-100 text-emerald-900";
              return (
                <li key={idx} className="bg-slate-50 border border-slate-200 rounded-lg p-3 text-sm flex items-start gap-3">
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
        </div>
      )}

      <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
        <h2 className="text-base font-extrabold text-slate-900">Recent Check History</h2>
        {recentRuns.length === 0 ? (
          <p className="text-sm text-slate-600">No recorded runs yet.</p>
        ) : (
          <ul className="divide-y divide-slate-100 text-sm">
            {recentRuns.map((run) => (
              <li key={run.id} className="py-3 flex flex-wrap items-center justify-between gap-2">
                <span className={`px-2.5 py-0.5 rounded-full border text-xs font-bold uppercase ${statusBadgeClasses(run.status)}`}>
                  {run.status}
                </span>
                <span className="text-slate-700">
                  HTTP {run.httpCode} • {run.latencyMs}ms • Forms: {run.formsDetected}
                </span>
                <span className="text-xs text-slate-600 font-mono">
                  {new Date(run.checkedAt).toISOString()}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {!row.whiteLabel && (
        <div className="text-center text-xs text-slate-600 pt-2">
          Conversion health verified by{" "}
          <Link href="/?utm_source=status_badge" className="font-bold text-blue-700 hover:underline">
            FlowSentinel — Automated Lead-Form &amp; Checkout Sentinel
          </Link>
        </div>
      )}
    </div>
  );
}
