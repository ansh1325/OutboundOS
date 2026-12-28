import { NextResponse } from "next/server";
import {
  applyPaidPlanUpgradeIdempotent,
  type PlanTier,
  verifyHmacWebhook,
  verifyStripeWebhookSignature,
} from "@/lib/billing/providers";

function resolveTier(raw: string | undefined): PlanTier {
  const clean = (raw || "").trim().toLowerCase();
  if (clean === "growth") return "growth";
  if (clean === "starter") return "starter";
  return "free";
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

    const evt = JSON.parse(rawBody) as {
      id?: string;
      type?: string;
      data?: {
        object?: {
          id?: string;
          payment_status?: string;
          customer?: string;
          subscription?: string;
          metadata?: Record<string, string>;
        };
      };
    };

    const obj = evt.data?.object || {};
    if (
      evt.type !== "checkout.session.completed" &&
      evt.type !== "checkout.session.async_payment_succeeded"
    ) {
      return NextResponse.json({ ok: true, ignored: evt.type || "unhandled" });
    }

    const workspaceId = obj.metadata?.workspace_id || "";
    const plan = resolveTier(obj.metadata?.plan);
    const paymentStatus = (obj.payment_status || "").toLowerCase();
    if (!evt.id || !workspaceId || plan === "free") {
      return NextResponse.json({ error: "Missing metadata on Stripe event" }, { status: 400 });
    }

    const applied = await applyPaidPlanUpgradeIdempotent({
      eventId: evt.id,
      provider: "stripe",
      workspaceId,
      plan,
      paymentStatus,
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
    if (!verifyHmacWebhook(rawBody, sig, secret, ts)) {
      return NextResponse.json({ error: "Invalid Dodo webhook signature" }, { status: 401 });
    }

    const evt = JSON.parse(rawBody) as {
      id?: string;
      event_id?: string;
      type?: string;
      data?: {
        payment_id?: string;
        status?: string;
        payment_status?: string;
        subscription_id?: string;
        customer_id?: string;
        metadata?: Record<string, string>;
      };
    };
    const data = evt.data || {};
    const status = (data.payment_status || data.status || "").toLowerCase();
    const eventId = evt.id || evt.event_id || data.payment_id || "";
    const workspaceId = data.metadata?.workspace_id || "";
    const plan = resolveTier(data.metadata?.plan);
    if (!eventId || !workspaceId || plan === "free") {
      return NextResponse.json({ error: "Missing workspace/plan metadata" }, { status: 400 });
    }

    const applied = await applyPaidPlanUpgradeIdempotent({
      eventId,
      provider: "dodo",
      workspaceId,
      plan,
      paymentStatus: status === "succeeded" || status === "active" || status === "paid" ? "paid" : status,
      customerId: data.customer_id,
      subscriptionId: data.subscription_id,
    });
    return NextResponse.json({ ok: true, ...applied });
  }

  // PayPal HMAC verification path
  const secret = (process.env.PAYPAL_WEBHOOK_SECRET || "").trim();
  if (!secret) {
    return NextResponse.json({ error: "PayPal webhook secret not configured" }, { status: 503 });
  }
  const sig = req.headers.get("x-paypal-signature") || req.headers.get("paypal-transmission-sig");
  if (!verifyHmacWebhook(rawBody, sig, secret)) {
    return NextResponse.json({ error: "Invalid PayPal webhook signature" }, { status: 401 });
  }

  const evt = JSON.parse(rawBody) as {
    id?: string;
    event_type?: string;
    resource?: {
      id?: string;
      status?: string;
      custom_id?: string;
    };
  };
  const [workspaceId = "", planRaw = ""] = (evt.resource?.custom_id || "").split(":");
  const plan = resolveTier(planRaw);
  const statusRaw = (evt.resource?.status || "").toLowerCase();
  const isPaid = statusRaw === "active" || statusRaw === "completed" || statusRaw === "paid";

  if (!evt.id || !workspaceId || plan === "free") {
    return NextResponse.json({ error: "Missing PayPal custom_id metadata" }, { status: 400 });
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
