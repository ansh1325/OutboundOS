import { NextResponse } from "next/server";
import { desc, eq } from "drizzle-orm";
import { z } from "zod";
import { getDb } from "@/db";
import { checkRuns, monitors } from "@/db/schema";
import { getConfiguredBillingProviders } from "@/lib/billing/providers";
import { getSessionCookieFromRequest, resolveAuthFromCookieValue } from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";
import { analyzeConversionFunnel, buildFailingDiagnostic } from "@/lib/sentinel/analyze-funnel";
import { createMonitorWithQuota } from "@/lib/sentinel/ledger";
import { validatePublicTargetUrl } from "@/lib/sentinel/ssrf-fetch";

const CreateMonitorSchema = z.object({
  name: z.string().trim().min(2).max(80),
  targetUrl: z.string().trim().min(3).max(512),
  flowType: z.enum(["lead_form", "checkout", "booking", "webhook"]).default("lead_form"),
  checkDnsAuth: z.boolean().default(true),
});

export async function GET(req: Request) {
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const db = await getDb();
  const rows = await db
    .select()
    .from(monitors)
    .where(eq(monitors.workspaceId, auth.workspaceId))
    .orderBy(desc(monitors.createdAt));
  return NextResponse.json(
    {
      ok: true,
      workspace: {
        id: auth.workspaceId,
        name: auth.workspaceName,
        plan: auth.plan,
        maxMonitors: auth.maxMonitors,
        whiteLabel: auth.whiteLabel,
      },
      billingProviders: getConfiguredBillingProviders(),
      monitors: rows,
    },
    { headers: { "Cache-Control": "no-store" } },
  );
}

export async function POST(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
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

  const parsed = CreateMonitorSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Valid monitor name, public URL, and flowType required" }, { status: 400 });
  }

  let safeUrl: string;
  try {
    safeUrl = validatePublicTargetUrl(parsed.data.targetUrl).toString();
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "Blocked target URL" },
      { status: 400 },
    );
  }

  let created;
  try {
    created = await createMonitorWithQuota({
      workspaceId: auth.workspaceId,
      name: parsed.data.name,
      targetUrl: safeUrl,
      flowType: parsed.data.flowType,
      checkDnsAuth: parsed.data.checkDnsAuth,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "";
    if (msg.startsWith("QUOTA_EXCEEDED:")) {
      return NextResponse.json(
        { error: "Monitor limit reached for current plan. Upgrade for more monitors.", code: "QUOTA_EXCEEDED" },
        { status: 402 },
      );
    }
    throw err;
  }

  // Run initial baseline check immediately and persist structured failure diagnostics if remote is offline
  let diag;
  try {
    diag = await analyzeConversionFunnel(safeUrl, {
      checkDnsAuth: parsed.data.checkDnsAuth,
      timeoutMs: 4500,
    });
  } catch (err) {
    diag = buildFailingDiagnostic(safeUrl, err, 0);
  }
  const db = await getDb();
  await db.insert(checkRuns).values({
    workspaceId: auth.workspaceId,
    monitorId: created.id,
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
  const [updated] = await db
    .update(monitors)
    .set({
      lastStatus: diag.status,
      lastLatencyMs: diag.latencyMs,
      lastSummary: diag.summaryText,
      lastCheckedAt: new Date(),
    })
    .where(eq(monitors.id, created.id))
    .returning();
  return NextResponse.json({ ok: true, monitor: updated || created, initialCheck: diag }, { status: 201 });
}
