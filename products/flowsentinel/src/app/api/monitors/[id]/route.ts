import { NextResponse } from "next/server";
import { and, desc, eq } from "drizzle-orm";
import { z } from "zod";
import { acquireWorkspaceLock, getDb } from "@/db";
import { checkRuns, monitors } from "@/db/schema";
import { getSessionCookieFromRequest, resolveAuthFromCookieValue } from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";
import { checkRateLimit } from "@/lib/security/rate-limit";
import { analyzeConversionFunnel } from "@/lib/sentinel/analyze-funnel";
import { appendAuditLedgerTx } from "@/lib/sentinel/ledger";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

const PatchMonitorSchema = z.object({
  name: z.string().trim().min(2).max(80).optional(),
  isActive: z.boolean().optional(),
  checkDnsAuth: z.boolean().optional(),
  runNow: z.boolean().optional(),
});

export async function GET(req: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;
  if (!UUID_RE.test(id)) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const db = await getDb();
  const rows = await db
    .select()
    .from(monitors)
    .where(and(eq(monitors.id, id), eq(monitors.workspaceId, auth.workspaceId)))
    .limit(1);

  const monitor = rows[0];
  if (!monitor) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }

  const history = await db
    .select()
    .from(checkRuns)
    .where(and(eq(checkRuns.monitorId, monitor.id), eq(checkRuns.workspaceId, auth.workspaceId)))
    .orderBy(desc(checkRuns.checkedAt))
    .limit(25);

  return NextResponse.json({ ok: true, monitor, history }, { headers: { "Cache-Control": "no-store" } });
}

export async function PATCH(req: Request, context: { params: Promise<{ id: string }> }) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }

  const { id } = await context.params;
  if (!UUID_RE.test(id)) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  let raw: unknown;
  try {
    raw = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }
  const parsed = PatchMonitorSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Invalid update payload" }, { status: 400 });
  }

  const db = await getDb();
  const rows = await db
    .select()
    .from(monitors)
    .where(and(eq(monitors.id, id), eq(monitors.workspaceId, auth.workspaceId)))
    .limit(1);

  const monitor = rows[0];
  if (!monitor) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }

  const updates: Partial<typeof monitors.$inferInsert> = {};
  if (parsed.data.name !== undefined) updates.name = parsed.data.name;
  if (parsed.data.isActive !== undefined) updates.isActive = parsed.data.isActive;
  if (parsed.data.checkDnsAuth !== undefined) updates.checkDnsAuth = parsed.data.checkDnsAuth;

  if (parsed.data.runNow) {
    const rlRun = await checkRateLimit(`runNow:${auth.workspaceId}`, 12, 60);
    if (!rlRun.allowed) {
      return NextResponse.json(
        { error: `On-demand check rate limit reached. Retry in ${rlRun.resetInSeconds}s.` },
        { status: 429 },
      );
    }
    let diag;
    try {
      diag = await analyzeConversionFunnel(monitor.targetUrl, {
        checkDnsAuth: parsed.data.checkDnsAuth ?? monitor.checkDnsAuth,
        timeoutMs: 4500,
      });
    } catch (err) {
      return NextResponse.json(
        { error: err instanceof Error ? err.message : "Target URL could not be inspected cleanly" },
        { status: 422 },
      );
    }
    await db.insert(checkRuns).values({
      workspaceId: auth.workspaceId,
      monitorId: monitor.id,
      status: diag.status,
      httpCode: diag.httpCode,
      latencyMs: diag.latencyMs,
      formsDetected: diag.formsDetected,
      bookingWidgetsJson: JSON.stringify(diag.bookingWidgets),
      checkoutSignalsJson: JSON.stringify(diag.checkoutSignals),
      dnsAuthJson: JSON.stringify(diag.dnsAuth),
      findingsJson: JSON.stringify(diag.findings),
      alertDispatched: false,
    });
    updates.lastStatus = diag.status;
    updates.lastLatencyMs = diag.latencyMs;
    updates.lastSummary = diag.summaryText;
    updates.lastCheckedAt = new Date();
  }

  if (Object.keys(updates).length > 0) {
    const [updated] = await db
      .update(monitors)
      .set(updates)
      .where(and(eq(monitors.id, id), eq(monitors.workspaceId, auth.workspaceId)))
      .returning();
    return NextResponse.json({ ok: true, monitor: updated });
  }

  return NextResponse.json({ ok: true, monitor });
}

export async function DELETE(req: Request, context: { params: Promise<{ id: string }> }) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }

  const { id } = await context.params;
  if (!UUID_RE.test(id)) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const db = await getDb();
  const deleted = await db.transaction(async (tx) => {
    await acquireWorkspaceLock(tx as unknown as Parameters<typeof acquireWorkspaceLock>[0], auth.workspaceId);
    const del = await tx
      .delete(monitors)
      .where(and(eq(monitors.id, id), eq(monitors.workspaceId, auth.workspaceId)))
      .returning({ id: monitors.id, targetUrl: monitors.targetUrl });
    if (del.length > 0) {
      await appendAuditLedgerTx(tx, auth.workspaceId, "MONITOR_DELETED", {
        monitorId: del[0].id,
        targetUrl: del[0].targetUrl,
      });
    }
    return del;
  });

  if (deleted.length === 0) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }

  return NextResponse.json({ ok: true, deletedId: id }, { headers: { "Cache-Control": "no-store" } });
}
