import { NextResponse } from "next/server";
import { eq } from "drizzle-orm";
import { z } from "zod";
import { getDb } from "@/db";
import { users, workspaceMembers, workspaces } from "@/db/schema";
import { buildSessionSetCookieHeader, createSessionForUser, hashPassword } from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";
import { checkRateLimit, extractClientIp } from "@/lib/security/rate-limit";

const SignupSchema = z.object({
  email: z.string().trim().email().max(254),
  name: z.string().trim().min(2).max(80),
  password: z.string().min(8).max(128),
  workspaceName: z.string().trim().min(2).max(80).optional(),
});

export async function POST(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }

  const ip = extractClientIp(req);
  const rl = await checkRateLimit(`signup:${ip}`, 10, 60);
  if (!rl.allowed) {
    return NextResponse.json({ error: "Too many signup attempts. Wait a moment." }, { status: 429 });
  }

  let raw: unknown;
  try {
    raw = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }

  const parsed = SignupSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Valid name, email, and 8+ character password required" }, { status: 400 });
  }

  const cleanEmail = parsed.data.email.toLowerCase();
  const db = await getDb();
  const existing = await db.select({ id: users.id }).from(users).where(eq(users.email, cleanEmail)).limit(1);
  if (existing.length > 0) {
    return NextResponse.json({ error: "An account with that email already exists" }, { status: 409 });
  }

  const passwordHash = await hashPassword(parsed.data.password);
  let created: { user: { id: string; email: string; name: string }; workspace: { id: string; name: string; plan: string } };
  try {
    created = await db.transaction(async (tx) => {
      const [u] = await tx
        .insert(users)
        .values({
          email: cleanEmail,
          name: parsed.data.name,
          passwordHash,
        })
        .returning({ id: users.id, email: users.email, name: users.name });

      const [ws] = await tx
        .insert(workspaces)
        .values({
          name: parsed.data.workspaceName || `${parsed.data.name}'s Workspace`,
          plan: "free",
          maxMonitors: 1,
          checkIntervalMinutes: 1440,
        })
        .returning({ id: workspaces.id, name: workspaces.name, plan: workspaces.plan });

      await tx.insert(workspaceMembers).values({
        workspaceId: ws.id,
        userId: u.id,
        role: "owner",
      });

      return { user: u, workspace: ws };
    });
  } catch (err) {
    const code = (err as { code?: string; cause?: { code?: string } })?.code || (err as { cause?: { code?: string } })?.cause?.code;
    if (code === "23505") {
      return NextResponse.json({ error: "An account with that email already exists" }, { status: 409 });
    }
    throw err;
  }

  const { cookieValue, expiresAt } = await createSessionForUser(created.user.id);
  const res = NextResponse.json(
    { ok: true, user: created.user, workspace: created.workspace },
    { status: 201, headers: { "Cache-Control": "no-store" } },
  );
  res.headers.set("Set-Cookie", buildSessionSetCookieHeader(cookieValue, expiresAt));
  return res;
}
