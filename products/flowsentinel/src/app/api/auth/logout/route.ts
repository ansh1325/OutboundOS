import { NextResponse } from "next/server";
import {
  buildClearSessionCookieHeader,
  getSessionCookieFromRequest,
  revokeSessionFromCookie,
} from "@/lib/security/auth";
import { assertSameOriginMutation } from "@/lib/security/origin";

export async function POST(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }
  await revokeSessionFromCookie(getSessionCookieFromRequest(req));
  const res = NextResponse.json({ ok: true });
  res.headers.set("Set-Cookie", buildClearSessionCookieHeader());
  return res;
}
