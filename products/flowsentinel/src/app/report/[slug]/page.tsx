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

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-10 space-y-6">
      <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-slate-600">
              Verified Conversion Flow Report
            </div>
            <h1 className="text-2xl font-extrabold text-slate-950 mt-1">{row.monitor.name}</h1>
            <div className="font-mono text-xs text-slate-600">{row.monitor.targetUrl}</div>
          </div>
          <span className="px-3 py-1 rounded-full border border-slate-300 bg-slate-100 text-xs font-extrabold uppercase text-slate-900">
            {row.monitor.lastStatus} • {row.monitor.lastLatencyMs}ms
          </span>
        </div>
        <p className="text-sm text-slate-700">{row.monitor.lastSummary || "Initial monitoring telemetry pending."}</p>
      </div>

      <div className="bg-white border border-slate-200 rounded-2xl p-6 space-y-3">
        <h2 className="text-base font-extrabold text-slate-900">Recent Check History</h2>
        {recentRuns.length === 0 ? (
          <p className="text-sm text-slate-600">No recorded runs yet.</p>
        ) : (
          <ul className="divide-y divide-slate-100 text-sm">
            {recentRuns.map((run) => (
              <li key={run.id} className="py-3 flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-slate-900 uppercase">{run.status}</span>
                <span className="text-slate-600">
                  HTTP {run.httpCode} • {run.latencyMs}ms • Forms: {run.formsDetected}
                </span>
                <span className="text-xs text-slate-500 font-mono">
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
