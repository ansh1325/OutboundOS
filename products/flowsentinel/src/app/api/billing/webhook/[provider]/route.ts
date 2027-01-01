import { NextResponse } from "next/server";
import {
  applyPaidPlanUpgradeIdempotent,
  handleSubscriptionCancellationIdempotent,
  type PlanTier,
  verifyDodoStandardWebhookSignature,
  verifyHmacWebhook,
  verifyStripeWebhookSignature,
} from "@/lib/billing/providers";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function resolveTier(raw: string | undefined): PlanTier {
  const clean = (raw || "").trim().toLowerCase();
  if (clean === "growth") return "growth";
  if (clean === "starter") return "starter";
  return "free";
}

function parseJsonSafe<T>(raw: string): T | null {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

export async function POST(req: Request, context: { params: Promise<{ provider: string }> }) {
  const { provider } = await context.params;
  if (!["dodo", "stripe", "paypal"].includes(provider)) {
    return NextResponse.json({ error: "Unknown billing provider" }, { status: 404 });
  }

  const rawBody = await req.text();

  if (provider === "stripe") {
    const secret = (process.env.STRIPE_WEBHOOK_SECRET || "").trim();
    if (!secret) {
      return NextResponse.json({ error: "Stripe webhook secret not configured" }, { status: 503 });
    }
    const sig = req.headers.get("stripe-signature");
    if (!verifyStripeWebhookSignature(rawBody, sig, secret)) {
      return NextResponse.json({ error: "Invalid Stripe webhook signature" }, { status: 401 });
    }

    const evt = parseJsonSafe<{
      id?: string;
      type?: string;
      data?: {
        object?: {
          id?: string;
          payment_status?: string;
          amount_total?: number;
          currency?: string;
          customer?: string;
          subscription?: string;
          metadata?: Record<string, string>;
        };
      };
    }>(rawBody);
    if (!evt) {
      return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
    }

    const obj = evt.data?.object || {};
    if (evt.type === "customer.subscription.deleted") {
      const workspaceId = obj.metadata?.workspace_id || "";
      if (!evt.id || !UUID_RE.test(workspaceId)) {
        return NextResponse.json({ ok: true, ignored: "missing_workspace_id_on_cancel" });
      }
      const cancelled = await handleSubscriptionCancellationIdempotent({
        eventId: evt.id,
        provider: "stripe",
        workspaceId,
      });
      return NextResponse.json({ ok: true, ...cancelled });
    }
    if (
      evt.type !== "checkout.session.completed" &&
      evt.type !== "checkout.session.async_payment_succeeded"
    ) {
      return NextResponse.json({ ok: true, ignored: evt.type || "unhandled" });
    }

    const workspaceId = obj.metadata?.workspace_id || "";
    const plan = resolveTier(obj.metadata?.plan);
    const paymentStatus = (obj.payment_status || "").toLowerCase();
    if (!evt.id || !UUID_RE.test(workspaceId) || plan === "free") {
      return NextResponse.json({ error: "Missing or invalid metadata on Stripe event" }, { status: 400 });
    }

    const applied = await applyPaidPlanUpgradeIdempotent({
      eventId: evt.id,
      provider: "stripe",
      workspaceId,
      plan,
      paymentStatus,
      amountCents: typeof obj.amount_total === "number" ? obj.amount_total : null,
      currency: obj.currency || null,
      customerId: obj.customer,
      subscriptionId: obj.subscription,
    });
    return NextResponse.json({ ok: true, ...applied });
  }

  if (provider === "dodo") {
    const secret = (process.env.DODO_WEBHOOK_SECRET || "").trim();
    if (!secret) {
      return NextResponse.json({ error: "Dodo webhook secret not configured" }, { status: 503 });
    }
    const sig = req.headers.get("webhook-signature") || req.headers.get("x-dodo-signature");
    const ts = req.headers.get("webhook-timestamp");
    const webhookId = req.headers.get("webhook-id");
    if (!verifyDodoStandardWebhookSignature(rawBody, webhookId, ts, sig, secret)) {
      return NextResponse.json({ error: "Invalid Dodo webhook signature" }, { status: 401 });
    }

    const evt = parseJsonSafe<{
      id?: string;
      event_id?: string;
      type?: string;
      data?: {
        payment_id?: string;
        status?: string;
        payment_status?: string;
        total_amount?: number;
        currency?: string;
        subscription_id?: string;
        customer_id?: string;
        metadata?: Record<string, string>;
      };
    }>(rawBody);
    if (!evt) {
      return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
    }
    const data = evt.data || {};
    const status = (data.payment_status || data.status || "").toLowerCase();
    const eventId = evt.id || evt.event_id || data.payment_id || "";
    const workspaceId = data.metadata?.workspace_id || "";
    if ((evt.type || "").toLowerCase().includes("cancel") || (evt.type || "").toLowerCase().includes("expired") || status === "cancelled") {
      if (!eventId || !UUID_RE.test(workspaceId)) {
        return NextResponse.json({ ok: true, ignored: "missing_workspace_id_on_cancel" });
      }
      const cancelled = await handleSubscriptionCancellationIdempotent({
        eventId,
        provider: "dodo",
        workspaceId,
      });
      return NextResponse.json({ ok: true, ...cancelled });
    }

    const plan = resolveTier(data.metadata?.plan);
    if (!eventId || !UUID_RE.test(workspaceId) || plan === "free") {
      return NextResponse.json({ error: "Missing or invalid workspace/plan metadata" }, { status: 400 });
    }

    const applied = await applyPaidPlanUpgradeIdempotent({
      eventId,
      provider: "dodo",
      workspaceId,
      plan,
      paymentStatus: status === "succeeded" || status === "active" || status === "paid" ? "paid" : status,
      amountCents: typeof data.total_amount === "number" ? data.total_amount : null,
      currency: data.currency || null,
      customerId: data.customer_id,
      subscriptionId: data.subscription_id,
    });
    return NextResponse.json({ ok: true, ...applied });
  }

  // PayPal HMAC verification path (requires signed timestamp)
  const secret = (process.env.PAYPAL_WEBHOOK_SECRET || "").trim();
  if (!secret) {
    return NextResponse.json({ error: "PayPal webhook secret not configured" }, { status: 503 });
  }
  const sig = req.headers.get("x-paypal-signature") || req.headers.get("paypal-transmission-sig");
  const ppTs = req.headers.get("x-paypal-timestamp") || req.headers.get("paypal-transmission-time");
  if (!ppTs || !verifyHmacWebhook(rawBody, sig, secret, ppTs)) {
    return NextResponse.json({ error: "Invalid PayPal webhook signature" }, { status: 401 });
  }

  const evt = parseJsonSafe<{
    id?: string;
    event_type?: string;
    resource?: {
      id?: string;
      status?: string;
      custom_id?: string;
    };
  }>(rawBody);
  if (!evt) {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }
  const [workspaceId = "", planRaw = ""] = (evt.resource?.custom_id || "").split(":");
  const evType = (evt.event_type || "").toUpperCase();
  if (evType.includes("CANCELLED") || evType.includes("SUSPENDED") || evType.includes("EXPIRED")) {
    if (!evt.id || !UUID_RE.test(workspaceId)) {
      return NextResponse.json({ ok: true, ignored: "missing_workspace_id_on_cancel" });
    }
    const cancelled = await handleSubscriptionCancellationIdempotent({
      eventId: evt.id,
      provider: "paypal",
      workspaceId,
    });
    return NextResponse.json({ ok: true, ...cancelled });
  }

  const plan = resolveTier(planRaw);
  const statusRaw = (evt.resource?.status || "").toLowerCase();
  const isPaid = statusRaw === "active" || statusRaw === "completed" || statusRaw === "paid";

  if (!evt.id || !UUID_RE.test(workspaceId) || plan === "free") {
    return NextResponse.json({ error: "Missing or invalid PayPal custom_id metadata" }, { status: 400 });
  }

  const applied = await applyPaidPlanUpgradeIdempotent({
    eventId: evt.id,
    provider: "paypal",
    workspaceId,
    plan,
    paymentStatus: isPaid ? "paid" : statusRaw,
    subscriptionId: evt.resource?.id,
  });
  return NextResponse.json({ ok: true, ...applied });
}
