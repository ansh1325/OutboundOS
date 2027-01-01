import { NextResponse } from "next/server";
import { z } from "zod";
import { createSelfServeCheckoutSession } from "@/lib/billing/providers";
import { getSessionCookieFromRequest, resolveAuthFromCookieValue } from "@/lib/security/auth";
import { assertSameOriginMutation, resolveSafeCheckoutOrigin } from "@/lib/security/origin";

const CheckoutSchema = z.object({
  plan: z.enum(["starter", "growth"]),
  provider: z.enum(["dodo", "stripe", "paypal"]).optional(),
});

export async function POST(req: Request) {
  const sameOrigin = assertSameOriginMutation(req);
  if (!sameOrigin.ok) {
    return NextResponse.json({ error: sameOrigin.error }, { status: sameOrigin.status });
  }

  const originCheck = resolveSafeCheckoutOrigin(req);
  if (!originCheck.ok) {
    return NextResponse.json({ error: originCheck.error }, { status: originCheck.status });
  }

  const auth = await resolveAuthFromCookieValue(getSessionCookieFromRequest(req));
  if (!auth) {
    return NextResponse.json({ error: "Please sign in or create a free account first" }, { status: 401 });
  }

  let raw: unknown;
  try {
    raw = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }

  const parsed = CheckoutSchema.safeParse(raw);
  if (!parsed.success) {
    return NextResponse.json({ error: "Valid plan ('starter' or 'growth') required" }, { status: 400 });
  }

  const envDefault = (process.env.BILLING_PROVIDER || "dodo").trim().toLowerCase();
  const provider =
    parsed.data.provider ||
    (envDefault === "stripe" || envDefault === "paypal" ? envDefault : "dodo");

  let session;
  try {
    session = await createSelfServeCheckoutSession({
      provider,
      plan: parsed.data.plan,
      workspaceId: auth.workspaceId,
      userEmail: auth.email,
      safeOrigin: originCheck.origin,
    });
  } catch (err) {
    console.error("[CHECKOUT] Upstream provider error:", err instanceof Error ? err.message : String(err));
    return NextResponse.json(
      { ok: false, error: "Payment provider temporarily unavailable. Please retry in a moment." },
      { status: 502 },
    );
  }

  if (!session.configured) {
    return NextResponse.json(
      {
        ok: false,
        configured: false,
        provider: session.provider,
        error: `Billing provider (${session.provider}) credentials are not yet configured in environment variables.`,
      },
      { status: 503 },
    );
  }

  return NextResponse.json({ ok: true, ...session });
}
