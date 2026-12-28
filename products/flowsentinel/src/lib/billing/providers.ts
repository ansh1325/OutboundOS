import crypto from "node:crypto";
import { eq } from "drizzle-orm";
import { getDb, acquireWorkspaceLock } from "@/db";
import { processedPaymentEvents, workspaces } from "@/db/schema";
import { appendAuditLedgerTx } from "@/lib/sentinel/ledger";

export type PlanTier = "free" | "starter" | "growth";

export const PLAN_CATALOG: Record<
  PlanTier,
  { name: string; priceUsd: number; maxMonitors: number; intervalMinutes: number; whiteLabel: boolean }
> = {
  free: { name: "Free Sandbox", priceUsd: 0, maxMonitors: 1, intervalMinutes: 1440, whiteLabel: false },
  starter: { name: "Starter Guard", priceUsd: 39, maxMonitors: 10, intervalMinutes: 15, whiteLabel: false },
  growth: { name: "Growth & Agency", priceUsd: 79, maxMonitors: 40, intervalMinutes: 5, whiteLabel: true },
};

export async function createSelfServeCheckoutSession(params: {
  provider: "dodo" | "stripe" | "paypal";
  plan: "starter" | "growth";
  workspaceId: string;
  userEmail: string;
  safeOrigin: string;
}): Promise<{ checkoutUrl: string; provider: string; configured: boolean }> {
  const successUrl = `${params.safeOrigin}/dashboard?upgraded=${params.plan}`;
  const cancelUrl = `${params.safeOrigin}/dashboard?checkout=canceled`;

  if (params.provider === "dodo") {
    const apiKey = (process.env.DODO_API_KEY || "").trim();
    const productId =
      params.plan === "growth"
        ? (process.env.DODO_GROWTH_PRODUCT_ID || "").trim()
        : (process.env.DODO_STARTER_PRODUCT_ID || "").trim();
    if (!apiKey || !productId) {
      return { checkoutUrl: "", provider: "dodo", configured: false };
    }
    const resp = await fetch("https://live.dodopayments.com/checkouts", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${apiKey}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        product_cart: [{ product_id: productId, quantity: 1 }],
        customer: { email: params.userEmail },
        return_url: successUrl,
        metadata: { workspace_id: params.workspaceId, plan: params.plan },
      }),
    });
    if (!resp.ok) {
      throw new Error(`Dodo checkout error (${resp.status})`);
    }
    const json = (await resp.json()) as { checkout_url?: string };
    return { checkoutUrl: json.checkout_url || "", provider: "dodo", configured: true };
  }

  if (params.provider === "stripe") {
    const secret = (process.env.STRIPE_SECRET_KEY || "").trim();
    const priceId =
      params.plan === "growth"
        ? (process.env.STRIPE_GROWTH_PRICE_ID || "").trim()
        : (process.env.STRIPE_STARTER_PRICE_ID || "").trim();
    if (!secret || !priceId) {
      return { checkoutUrl: "", provider: "stripe", configured: false };
    }
    const body = new URLSearchParams({
      mode: "subscription",
      "line_items[0][price]": priceId,
      "line_items[0][quantity]": "1",
      customer_email: params.userEmail,
      success_url: successUrl,
      cancel_url: cancelUrl,
      "metadata[workspace_id]": params.workspaceId,
      "metadata[plan]": params.plan,
    });
    const resp = await fetch("https://api.stripe.com/v1/checkout/sessions", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${secret}`,
        "Content-Type": "application/x-www-form-urlencoded",
      },
      body: body.toString(),
    });
    if (!resp.ok) {
      throw new Error(`Stripe checkout error (${resp.status})`);
    }
    const json = (await resp.json()) as { url?: string };
    return { checkoutUrl: json.url || "", provider: "stripe", configured: true };
  }

  // PayPal Subscriptions REST path
  const ppClient = (process.env.PAYPAL_CLIENT_ID || "").trim();
  const ppSecret = (process.env.PAYPAL_CLIENT_SECRET || "").trim();
  const ppPlanId =
    params.plan === "growth"
      ? (process.env.PAYPAL_GROWTH_PLAN_ID || "").trim()
      : (process.env.PAYPAL_STARTER_PLAN_ID || "").trim();
  if (!ppClient || !ppSecret || !ppPlanId) {
    return { checkoutUrl: "", provider: "paypal", configured: false };
  }
  const authResp = await fetch("https://api-m.paypal.com/v1/oauth2/token", {
    method: "POST",
    headers: {
      Authorization: `Basic ${Buffer.from(`${ppClient}:${ppSecret}`).toString("base64")}`,
      "Content-Type": "application/x-www-form-urlencoded",
    },
    body: "grant_type=client_credentials",
  });
  if (!authResp.ok) throw new Error(`PayPal auth error (${authResp.status})`);
  const { access_token } = (await authResp.json()) as { access_token: string };
  const subResp = await fetch("https://api-m.paypal.com/v1/billing/subscriptions", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${access_token}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      plan_id: ppPlanId,
      custom_id: `${params.workspaceId}:${params.plan}`,
      application_context: {
        return_url: successUrl,
        cancel_url: cancelUrl,
      },
    }),
  });
  if (!subResp.ok) throw new Error(`PayPal subscription error (${subResp.status})`);
  const subJson = (await subResp.json()) as { links?: Array<{ rel?: string; href?: string }> };
  const approve = (subJson.links || []).find((l) => l.rel === "approve")?.href || "";
  return { checkoutUrl: approve, provider: "paypal", configured: true };
}

export function verifyStripeWebhookSignature(
  rawBody: string,
  sigHeader: string | null,
  webhookSecret: string,
  toleranceSeconds: number = 300,
): boolean {
  if (!sigHeader || !webhookSecret) return false;
  let ts = "";
  const v1Sigs: string[] = [];
  for (const part of sigHeader.split(",")) {
    const [k, v] = part.split("=");
    if (k === "t") ts = v;
    if (k === "v1") v1Sigs.push(v);
  }
  const tsNum = Number(ts);
  if (!ts || Number.isNaN(tsNum) || v1Sigs.length === 0) return false;
  if (Math.abs(Math.floor(Date.now() / 1000) - tsNum) > toleranceSeconds) return false;

  const expected = crypto.createHmac("sha256", webhookSecret).update(`${ts}.${rawBody}`).digest("hex");
  const expBuf = Buffer.from(expected, "utf8");
  return v1Sigs.some((sig) => {
    const sBuf = Buffer.from(sig, "utf8");
    return sBuf.length === expBuf.length && crypto.timingSafeEqual(sBuf, expBuf);
  });
}

export function verifyHmacWebhook(
  rawBody: string,
  providedSignature: string | null,
  secret: string,
  timestampHeader?: string | null,
  toleranceSeconds: number = 300,
): boolean {
  if (!providedSignature || !secret) return false;
  let payloadToSign = rawBody;
  if (timestampHeader) {
    const tsNum = Number(timestampHeader);
    if (Number.isNaN(tsNum) || Math.abs(Math.floor(Date.now() / 1000) - tsNum) > toleranceSeconds) {
      return false;
    }
    payloadToSign = `${timestampHeader}.${rawBody}`;
  }
  const cleanSig = providedSignature.replace(/^v1,/, "").trim();
  const expectedHex = crypto.createHmac("sha256", secret).update(payloadToSign).digest("hex");
  const expectedB64 = crypto.createHmac("sha256", secret).update(payloadToSign).digest("base64");
  const candidates = [expectedHex, expectedB64];
  return candidates.some((exp) => {
    const a = Buffer.from(cleanSig, "utf8");
    const b = Buffer.from(exp, "utf8");
    return a.length === b.length && crypto.timingSafeEqual(a, b);
  });
}

export async function applyPaidPlanUpgradeIdempotent(params: {
  eventId: string;
  provider: string;
  workspaceId: string;
  plan: PlanTier;
  paymentStatus: string;
  customerId?: string;
  subscriptionId?: string;
}): Promise<{ applied: boolean; duplicate?: boolean; reason?: string }> {
  if (params.paymentStatus !== "paid" && params.paymentStatus !== "succeeded") {
    return { applied: false, reason: `unpaid_status:${params.paymentStatus}` };
  }

  const tierCfg = PLAN_CATALOG[params.plan];
  if (!tierCfg) {
    return { applied: false, reason: "invalid_plan" };
  }

  const db = await getDb();
  return db.transaction(async (tx) => {
    await acquireWorkspaceLock(tx as unknown as Parameters<typeof acquireWorkspaceLock>[0], params.workspaceId);

    const insertedEvent = await tx
      .insert(processedPaymentEvents)
      .values({
        eventId: params.eventId,
        provider: params.provider,
        workspaceId: params.workspaceId,
      })
      .onConflictDoNothing({ target: processedPaymentEvents.eventId })
      .returning({ eventId: processedPaymentEvents.eventId });

    if (insertedEvent.length === 0) {
      return { applied: false, duplicate: true };
    }

    await tx
      .update(workspaces)
      .set({
        plan: params.plan,
        maxMonitors: tierCfg.maxMonitors,
        checkIntervalMinutes: tierCfg.intervalMinutes,
        whiteLabel: tierCfg.whiteLabel,
        billingCustomerId: params.customerId || null,
        billingSubscriptionId: params.subscriptionId || null,
      })
      .where(eq(workspaces.id, params.workspaceId));

    await appendAuditLedgerTx(tx, params.workspaceId, "PLAN_UPGRADED", {
      eventId: params.eventId,
      provider: params.provider,
      plan: params.plan,
      maxMonitors: tierCfg.maxMonitors,
    });

    return { applied: true };
  });
}
