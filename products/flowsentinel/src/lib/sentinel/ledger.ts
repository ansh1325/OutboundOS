import crypto from "node:crypto";
import { desc, eq, sql } from "drizzle-orm";
import { acquireWorkspaceLock, getDb } from "@/db";
import { auditLedger, monitors, workspaces } from "@/db/schema";

type TxDb = Parameters<Parameters<Awaited<ReturnType<typeof getDb>>["transaction"]>[0]>[0];

export async function appendAuditLedgerTx(
  tx: TxDb,
  workspaceId: string,
  eventType: string,
  payload: Record<string, unknown>,
): Promise<string> {
  const prevRows = await tx
    .select({ eventHash: auditLedger.eventHash })
    .from(auditLedger)
    .where(eq(auditLedger.workspaceId, workspaceId))
    .orderBy(desc(auditLedger.id))
    .limit(1);

  const prevHash = prevRows[0]?.eventHash || "GENESIS";
  const payloadJson = JSON.stringify(payload);
  const eventHash = crypto
    .createHash("sha256")
    .update(`${workspaceId}|${eventType}|${prevHash}|${payloadJson}`)
    .digest("hex");

  await tx.insert(auditLedger).values({
    workspaceId,
    eventType,
    payloadJson,
    prevHash,
    eventHash,
  });

  return eventHash;
}

export async function createMonitorWithQuota(params: {
  workspaceId: string;
  name: string;
  targetUrl: string;
  flowType: string;
  checkDnsAuth: boolean;
}) {
  const db = await getDb();
  return db.transaction(async (tx) => {
    await acquireWorkspaceLock(tx as unknown as Parameters<typeof acquireWorkspaceLock>[0], params.workspaceId);

    const wsRows = await tx
      .select({ maxMonitors: workspaces.maxMonitors, plan: workspaces.plan })
      .from(workspaces)
      .where(eq(workspaces.id, params.workspaceId))
      .limit(1);

    const ws = wsRows[0];
    if (!ws) {
      throw new Error("WORKSPACE_NOT_FOUND");
    }

    const cntRows = await tx
      .select({ cnt: sql<number>`count(*)::int` })
      .from(monitors)
      .where(eq(monitors.workspaceId, params.workspaceId));
    const currentCount = Number(cntRows[0]?.cnt ?? 0);

    if (currentCount >= ws.maxMonitors) {
      throw new Error(`QUOTA_EXCEEDED:${currentCount}:${ws.maxMonitors}`);
    }

    const slugSuffix = crypto.randomBytes(6).toString("base64url");
    const slugBase = params.name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "")
      .slice(0, 24);
    const publicReportSlug = `${slugBase || "monitor"}-${slugSuffix}`;

    const inserted = await tx
      .insert(monitors)
      .values({
        workspaceId: params.workspaceId,
        name: params.name,
        targetUrl: params.targetUrl,
        flowType: params.flowType,
        checkDnsAuth: params.checkDnsAuth,
        publicReportSlug,
      })
      .returning();

    const monitor = inserted[0];
    await appendAuditLedgerTx(tx, params.workspaceId, "MONITOR_CREATED", {
      monitorId: monitor.id,
      targetUrl: monitor.targetUrl,
      flowType: monitor.flowType,
    });

    return monitor;
  });
}
