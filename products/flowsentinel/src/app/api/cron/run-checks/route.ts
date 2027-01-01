import { NextResponse } from "next/server";
import { and, eq, sql } from "drizzle-orm";
import { acquireWorkspaceLock, getDb } from "@/db";
import { checkRuns, monitors, workspaces } from "@/db/schema";
import { verifyTimingSafeSecret } from "@/lib/security/origin";
import { dispatchIncidentAlerts } from "@/lib/sentinel/alerts";
import { analyzeConversionFunnel, buildFailingDiagnostic } from "@/lib/sentinel/analyze-funnel";
import { appendAuditLedgerTx } from "@/lib/sentinel/ledger";

export async function POST(req: Request) {
  const configuredSecret = (process.env.CRON_SECRET || "").trim();
  if (!configuredSecret) {
    return NextResponse.json({ error: "CRON_SECRET is not configured" }, { status: 503 });
  }

  const authHeader = req.headers.get("authorization") || "";
  const provided = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
  if (!verifyTimingSafeSecret(provided, configuredSecret)) {
    return NextResponse.json({ error: "Forbidden" }, { status: 403 });
  }

  const db = await getDb();
  const nowMs = Date.now();
  const candidates = await db
    .select({
      id: monitors.id,
      workspaceId: monitors.workspaceId,
      name: monitors.name,
      targetUrl: monitors.targetUrl,
      checkDnsAuth: monitors.checkDnsAuth,
      lastStatus: monitors.lastStatus,
      lastCheckedAt: monitors.lastCheckedAt,
      checkIntervalMinutes: workspaces.checkIntervalMinutes,
    })
    .from(monitors)
    .innerJoin(workspaces, eq(monitors.workspaceId, workspaces.id))
    .where(eq(monitors.isActive, true))
    .orderBy(sql`${monitors.lastCheckedAt} ASC NULLS FIRST`)
    .limit(100);

  const activeMonitors = candidates
    .filter((mon) => {
      if (!mon.lastCheckedAt) return true;
      const intervalMs = Math.max(1, Number(mon.checkIntervalMinutes || 15)) * 60_000;
      return nowMs - new Date(mon.lastCheckedAt).getTime() >= intervalMs;
    })
    .slice(0, 30);

  let checked = 0;
  let alertsSent = 0;
  const BATCH_SIZE = 3;

  for (let i = 0; i < activeMonitors.length; i += BATCH_SIZE) {
    const batch = activeMonitors.slice(i, i + BATCH_SIZE);
    const results = await Promise.allSettled(
      batch.map(async (mon) => {
        const startedAt = Date.now();
        let diag;
        try {
          diag = await analyzeConversionFunnel(mon.targetUrl, {
            checkDnsAuth: mon.checkDnsAuth,
            timeoutMs: 4000,
          });
        } catch (err) {
          diag = buildFailingDiagnostic(mon.targetUrl, err, Date.now() - startedAt);
        }

        const shouldAlert = diag.status !== "healthy" && mon.lastStatus !== diag.status;
        let dispatched = 0;
        if (shouldAlert) {
          dispatched = await dispatchIncidentAlerts({
            workspaceId: mon.workspaceId,
            monitorName: mon.name,
            targetUrl: mon.targetUrl,
            status: diag.status,
            summaryText: diag.summaryText,
          });
        }

        await db.transaction(async (tx) => {
          await acquireWorkspaceLock(
            tx as unknown as Parameters<typeof acquireWorkspaceLock>[0],
            mon.workspaceId,
          );
          await tx.insert(checkRuns).values({
            workspaceId: mon.workspaceId,
            monitorId: mon.id,
            status: diag.status,
            httpCode: diag.httpCode,
            latencyMs: diag.latencyMs,
            formsDetected: diag.formsDetected,
            bookingWidgetsJson: JSON.stringify(diag.bookingWidgets),
            checkoutSignalsJson: JSON.stringify(diag.checkoutSignals),
            dnsAuthJson: JSON.stringify(diag.dnsAuth),
            findingsJson: JSON.stringify(diag.findings),
            alertDispatched: dispatched > 0,
          });
          await tx
            .update(monitors)
            .set({
              lastStatus: diag.status,
              lastLatencyMs: diag.latencyMs,
              lastSummary: diag.summaryText,
              lastCheckedAt: new Date(),
            })
            .where(and(eq(monitors.id, mon.id), eq(monitors.workspaceId, mon.workspaceId)));

          await appendAuditLedgerTx(tx, mon.workspaceId, "CRON_CHECK_COMPLETED", {
            monitorId: mon.id,
            status: diag.status,
            httpCode: diag.httpCode,
          });
        });

        return dispatched;
      }),
    );

    for (const r of results) {
      if (r.status === "fulfilled") {
        checked += 1;
        alertsSent += r.value;
      }
    }
  }

  return NextResponse.json({ ok: true, checked, alertsSent }, { headers: { "Cache-Control": "no-store" } });
}
