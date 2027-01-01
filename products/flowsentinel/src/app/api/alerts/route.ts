import { NextResponse } from "next/server";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
import { and, desc, eq } from "drizzle-orm";
import { z } from "zod";
import { getDb } from "@/db";
import { alertChannels } from "@/db/schema";
import { getSessionCookieFromRequest, resolveAuthFromCookieValue } from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";
import { validatePublicTargetUrl } from "@/lib/sentinel/ssrf-fetch";

const CreateAlertSchema = z.object({
  channelType: z.enum(["email", "slack", "telegram", "discord", "webhook"]),
  destination: z.string().trim().min(3).max(400),
});

export async function GET(req: Request) {
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const db = await getDb();
  const rows = await db
    .select()
    .from(alertChannels)
    .where(eq(alertChannels.workspaceId, auth.workspaceId))
    .orderBy(desc(alertChannels.createdAt));
  return NextResponse.json({ ok: true, channels: rows });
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

  const parsed = CreateAlertSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Valid alert channel type and destination required" }, { status: 400 });
  }

  let cleanDest = parsed.data.destination;
  if (parsed.data.channelType === "email") {
    if (!z.string().email().safeParse(cleanDest).success) {
      return NextResponse.json({ error: "Valid alert email required" }, { status: 400 });
    }
  } else if (parsed.data.channelType === "telegram") {
    if (!/^-?\d{5,20}$/.test(cleanDest)) {
      return NextResponse.json({ error: "Valid numeric Telegram chat ID required" }, { status: 400 });
    }
  } else {
    try {
      cleanDest = validatePublicTargetUrl(cleanDest).toString();
    } catch (err) {
      return NextResponse.json(
        { error: err instanceof Error ? err.message : "Blocked webhook destination" },
        { status: 400 },
      );
    }
  }

  const db = await getDb();
  const [created] = await db
    .insert(alertChannels)
    .values({
      workspaceId: auth.workspaceId,
      channelType: parsed.data.channelType,
      destination: cleanDest,
    })
    .returning();

  return NextResponse.json({ ok: true, channel: created }, { status: 201 });
}

export async function DELETE(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }
  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }
  const id = new URL(req.url).searchParams.get("id") || "";
  if (!UUID_RE.test(id)) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  const db = await getDb();
  const deleted = await db
    .delete(alertChannels)
    .where(and(eq(alertChannels.id, id), eq(alertChannels.workspaceId, auth.workspaceId)))
    .returning({ id: alertChannels.id });

  if (deleted.length === 0) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  return NextResponse.json({ ok: true });
}
