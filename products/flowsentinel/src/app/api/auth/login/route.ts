import { NextResponse } from "next/server";
import { eq } from "drizzle-orm";
import { z } from "zod";
import { getDb } from "@/db";
import { users } from "@/db/schema";
import { buildSessionSetCookieHeader, createSessionForUser, verifyDummyPasswordWork, verifyPassword } from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";
import { checkRateLimit, extractClientIp } from "@/lib/security/rate-limit";

const LoginSchema = z.object({
  email: z.string().trim().email().max(254),
  password: z.string().min(1).max(128),
});

export async function POST(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }

  const ip = extractClientIp(req);
  const rl = await checkRateLimit(`login:${ip}`, 15, 60);
  if (!rl.allowed) {
    return NextResponse.json({ error: "Too many login attempts" }, { status: 429 });
  }

  let raw: unknown;
  try {
    raw = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }

  const parsed = LoginSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Valid email and password required" }, { status: 400 });
  }

  const cleanEmail = parsed.data.email.toLowerCase();
  const acctRl = await checkRateLimit(`login:email:${cleanEmail}`, 10, 300);
  if (!acctRl.allowed) {
    return NextResponse.json({ error: "Too many login attempts for this account" }, { status: 429 });
  }

  const db = await getDb();
  const rows = await db
    .select()
    .from(users)
    .where(eq(users.email, cleanEmail))
    .limit(1);

  const user = rows[0];
  if (!user) {
    // Equalize scrypt work factor so missing vs wrong-password response timing matches
    await verifyDummyPasswordWork(parsed.data.password);
    return NextResponse.json({ error: "Invalid email or password" }, { status: 401 });
  }
  if (!(await verifyPassword(parsed.data.password, user.passwordHash))) {
    return NextResponse.json({ error: "Invalid email or password" }, { status: 401 });
  }

  const { cookieValue, expiresAt } = await createSessionForUser(user.id);
  const res = NextResponse.json(
    { ok: true, user: { id: user.id, email: user.email, name: user.name } },
    { headers: { "Cache-Control": "no-store" } },
  );
  res.headers.set("Set-Cookie", buildSessionSetCookieHeader(cookieValue, expiresAt));
  return res;
}
