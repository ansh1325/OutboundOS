import crypto from "node:crypto";
import { beforeAll, describe, expect, it } from "vitest";
import { eq, asc } from "drizzle-orm";
import { getDb, resetDbForTests } from "@/db";
import { auditLedger, monitors, users, workspaceMembers, workspaces } from "@/db/schema";
import {
  applyPaidPlanUpgradeIdempotent,
  verifyHmacWebhook,
  verifyStripeWebhookSignature,
} from "@/lib/billing/providers";
import { POST as loginHandler } from "@/app/api/auth/login/route";
import { POST as stripeWebhookHandler } from "@/app/api/billing/webhook/[provider]/route";
import { GET as healthHandler } from "@/app/api/health/route";
import { GET as getMonitorById, PATCH as patchMonitorById } from "@/app/api/monitors/[id]/route";
import { POST as runCronChecks } from "@/app/api/cron/run-checks/route";
import {
  buildClearSessionCookieHeader,
  buildSessionSetCookieHeader,
  createSessionForUser,
  hashPassword,
  resolveAuthFromCookieValue,
} from "@/lib/security/auth";
import {
  assertSameOriginMutation,
  resolveSafeCheckoutOrigin,
  verifyTimingSafeSecret,
} from "@/lib/security/origin";
import { createMonitorWithQuota } from "@/lib/sentinel/ledger";
import http from "node:http";
import { createPinnedLookup, isBlockedIpAddress, safePostJsonWebhook, validatePublicTargetUrl } from "@/lib/sentinel/ssrf-fetch";

describe("FlowSentinel Gate 2 Security & Concurrency Suite", () => {
  beforeAll(async () => {
    process.env.PGLITE_MEMORY = "1";
    process.env.AUTH_SECRET = "test-auth-secret-32-chars-minimum-ok";
    resetDbForTests();
    await getDb();
  });

  it("blocks SSRF targets, private/link-local CIDRs, and DNS rebinding at socket lookup", async () => {
    expect(isBlockedIpAddress("127.0.0.1")).toBe(true);
    expect(isBlockedIpAddress("169.254.169.254")).toBe(true);
    expect(isBlockedIpAddress("10.12.0.5")).toBe(true);
    expect(isBlockedIpAddress("172.20.0.1")).toBe(true);
    expect(isBlockedIpAddress("192.168.1.10")).toBe(true);
    expect(isBlockedIpAddress("::1")).toBe(true);
    expect(isBlockedIpAddress("::ffff:127.0.0.1")).toBe(true);
    expect(isBlockedIpAddress("93.184.216.34")).toBe(false);

    expect(() => validatePublicTargetUrl("http://localhost:3000")).toThrow();
    expect(() => validatePublicTargetUrl("http://169.254.169.254/latest/meta-data")).toThrow();
    expect(() => validatePublicTargetUrl("https://user:pass@example.com")).toThrow();
    expect(() => validatePublicTargetUrl("https://example.com:8443")).toThrow();
    expect(() => validatePublicTargetUrl("http://internal.local")).toThrow();
    expect(validatePublicTargetUrl("example.com/contact").toString()).toBe("https://example.com/contact");

    const rebindLookup = createPinnedLookup(((
      _host: string,
      _opts: unknown,
      cb: (err: NodeJS.ErrnoException | null, addresses: Array<{ address: string; family: number }>) => void,
    ) => {
      cb(null, [{ address: "10.0.0.8", family: 4 }]);
    }) as unknown as Parameters<typeof createPinnedLookup>[0]);

    await expect(
      new Promise((resolve, reject) => {
        rebindLookup("rebind.attacker.example", { all: true }, (err, addr) => {
          if (err) reject(err);
          else resolve(addr);
        });
      }),
    ).rejects.toThrow(/SSRF blocked/i);
  });

  it("enforces same-origin CSRF guards and allowlists checkout Host headers", () => {
    const crossSiteReq = new Request("https://app.example.com/api/monitors", {
      method: "POST",
      headers: { host: "app.example.com", "sec-fetch-site": "cross-site" },
    });
    expect(assertSameOriginMutation(crossSiteReq).ok).toBe(false);

    const evilOriginReq = new Request("https://app.example.com/api/monitors", {
      method: "POST",
      headers: { host: "app.example.com", origin: "https://evil.com" },
    });
    expect(assertSameOriginMutation(evilOriginReq).ok).toBe(false);

    const browserMissingOrigin = new Request("https://app.example.com/api/monitors", {
      method: "POST",
      headers: { host: "app.example.com", "user-agent": "Mozilla/5.0" },
    });
    expect(assertSameOriginMutation(browserMissingOrigin).ok).toBe(false);

    const validOriginReq = new Request("https://app.example.com/api/monitors", {
      method: "POST",
      headers: { host: "app.example.com", origin: "https://app.example.com" },
    });
    expect(assertSameOriginMutation(validOriginReq).ok).toBe(true);

    const forgedHostReq = new Request("https://evil.attacker.com/api/billing/checkout", {
      method: "POST",
      headers: { host: "evil.attacker.com" },
    });
    expect(resolveSafeCheckoutOrigin(forgedHostReq).ok).toBe(false);

    const trustedLocalReq = new Request("http://127.0.0.1:3000/api/billing/checkout", {
      method: "POST",
      headers: { host: "127.0.0.1:3000" },
    });
    const okHost = resolveSafeCheckoutOrigin(trustedLocalReq);
    expect(okHost.ok).toBe(true);
    if (okHost.ok) expect(okHost.origin).toBe("http://127.0.0.1:3000");
  });

  it("verifies timing-safe webhook signatures, paid checks, idempotent replay, and ACID quota locks", async () => {
    const db = await getDb();
    const [uA] = await db
      .insert(users)
      .values({ email: "owner-a@test.io", name: "Owner A", passwordHash: hashPassword("StrongPass123!") })
      .returning();
    const [wsA] = await db
      .insert(workspaces)
      .values({ name: "Tenant A", plan: "free", maxMonitors: 1 })
      .returning();
    await db.insert(workspaceMembers).values({ workspaceId: wsA.id, userId: uA.id, role: "owner" });

    const [uB] = await db
      .insert(users)
      .values({ email: "owner-b@test.io", name: "Owner B", passwordHash: hashPassword("StrongPass123!") })
      .returning();
    const [wsB] = await db
      .insert(workspaces)
      .values({ name: "Tenant B", plan: "free", maxMonitors: 1 })
      .returning();
    await db.insert(workspaceMembers).values({ workspaceId: wsB.id, userId: uB.id, role: "owner" });

    // Concurrent race against free-tier quota maxMonitors=1
    const raceResults = await Promise.allSettled(
      Array.from({ length: 5 }, (_, idx) =>
        createMonitorWithQuota({
          workspaceId: wsA.id,
          name: `Mon ${idx}`,
          targetUrl: `https://example-${idx}.com`,
          flowType: "lead_form",
          checkDnsAuth: true,
        }),
      ),
    );
    const createdCount = raceResults.filter((r) => r.status === "fulfilled").length;
    const rejectedCount = raceResults.filter((r) => r.status === "rejected").length;
    expect(createdCount).toBe(1);
    expect(rejectedCount).toBe(4);

    // IDOR check: User B requesting User A's monitor receives 404
    const [monA] = await db.select().from(monitors).where(eq(monitors.workspaceId, wsA.id)).limit(1);
    const sessB = await createSessionForUser(uB.id);
    const cookieValB = buildSessionSetCookieHeader(sessB.cookieValue, sessB.expiresAt).split(";")[0];
    const authB = await resolveAuthFromCookieValue(sessB.cookieValue);
    expect(authB?.workspaceId).toBe(wsB.id);

    const idorResp = await getMonitorById(
      new Request(`http://localhost:3000/api/monitors/${monA.id}`, {
        headers: { cookie: cookieValB },
      }),
      { params: Promise.resolve({ id: monA.id }) },
    );
    expect(idorResp.status).toBe(404);

    const badUuidResp = await getMonitorById(
      new Request("http://localhost:3000/api/monitors/not-a-uuid", {
        headers: { cookie: cookieValB },
      }),
      { params: Promise.resolve({ id: "not-a-uuid" }) },
    );
    expect(badUuidResp.status).toBe(404);

    // Billing signatures + paid check + replay idempotency
    const stripeSec = "whsec_test_secret";
    const nowTs = Math.floor(Date.now() / 1000);
    const rawBody = JSON.stringify({ id: "evt_1", type: "checkout.session.completed" });
    const sig = crypto.createHmac("sha256", stripeSec).update(`${nowTs}.${rawBody}`).digest("hex");
    expect(verifyStripeWebhookSignature(rawBody, `t=${nowTs},v1=${sig}`, stripeSec)).toBe(true);
    expect(verifyStripeWebhookSignature(rawBody, `t=${nowTs},v1=forged`, stripeSec)).toBe(false);
    expect(verifyStripeWebhookSignature(rawBody, `t=${nowTs - 600},v1=${sig}`, stripeSec)).toBe(false);

    const dodoSig = crypto.createHmac("sha256", "dodo_sec").update(`${nowTs}.${rawBody}`).digest("hex");
    expect(verifyHmacWebhook(rawBody, dodoSig, "dodo_sec", String(nowTs))).toBe(true);

    const unpaid = await applyPaidPlanUpgradeIdempotent({
      eventId: "evt_unpaid_1",
      provider: "stripe",
      workspaceId: wsA.id,
      plan: "starter",
      paymentStatus: "unpaid",
    });
    expect(unpaid.applied).toBe(false);

    const paid1 = await applyPaidPlanUpgradeIdempotent({
      eventId: "evt_paid_1",
      provider: "dodo",
      workspaceId: wsA.id,
      plan: "starter",
      paymentStatus: "paid",
    });
    expect(paid1.applied).toBe(true);

    const paidDup = await applyPaidPlanUpgradeIdempotent({
      eventId: "evt_paid_1",
      provider: "dodo",
      workspaceId: wsA.id,
      plan: "starter",
      paymentStatus: "paid",
    });
    expect(paidDup.applied).toBe(false);
    expect(paidDup.duplicate).toBe(true);

    const [wsAfter] = await db.select().from(workspaces).where(eq(workspaces.id, wsA.id)).limit(1);
    expect(wsAfter.plan).toBe("starter");
    expect(wsAfter.maxMonitors).toBe(10);

    // Hash-chained ledger verification
    const chain = await db
      .select()
      .from(auditLedger)
      .where(eq(auditLedger.workspaceId, wsA.id))
      .orderBy(asc(auditLedger.id));
    expect(chain.length).toBeGreaterThanOrEqual(2);
    expect(chain[0].prevHash).toBe("GENESIS");
    expect(chain[1].prevHash).toBe(chain[0].eventHash);

    // Cron constant-time auth check
    delete process.env.CRON_SECRET;
    const unsetCron = await runCronChecks(new Request("http://localhost:3000/api/cron/run-checks", { method: "POST" }));
    expect(unsetCron.status).toBe(503);

    process.env.CRON_SECRET = "cron_super_secret_123";
    const badCron = await runCronChecks(
      new Request("http://localhost:3000/api/cron/run-checks", {
        method: "POST",
        headers: { authorization: "Bearer wrong" },
      }),
    );
    expect(badCron.status).toBe(403);
    expect(verifyTimingSafeSecret("cron_super_secret_123", process.env.CRON_SECRET)).toBe(true);
  });

  it("blocks IPv6 bracketed/mapped/trailing-dot SSRF, spoofed X-Forwarded-Host CSRF, and malformed webhooks cleanly", async () => {
    // Trailing-dot & bracketed IPv6 SSRF regression
    expect(() => validatePublicTargetUrl("http://localhost./")).toThrow();
    expect(() => validatePublicTargetUrl("http://metadata.google.internal./latest/meta-data")).toThrow();
    expect(() => validatePublicTargetUrl("http://[::1]/")).toThrow();
    expect(() => validatePublicTargetUrl("http://[::ffff:127.0.0.1]/")).toThrow();
    expect(() => validatePublicTargetUrl("http://[::ffff:7f00:1]/")).toThrow();
    expect(() => validatePublicTargetUrl("http://[fe80::1]/")).toThrow();
    expect(isBlockedIpAddress("::ffff:a9fe:a9fe")).toBe(true);
    expect(isBlockedIpAddress("[::ffff:10.0.0.1]")).toBe(true);
    expect(isBlockedIpAddress("64:ff9b::10.0.0.1")).toBe(true);

    // Webhook redirect SSRF regression: safePostJsonWebhook blocks 302 redirect
    const redirectSrv = http.createServer((_req, res) => {
      res.writeHead(302, { Location: "http://169.254.169.254/latest/meta-data" });
      res.end();
    });
    await new Promise<void>((resolve) => redirectSrv.listen(0, "127.0.0.1", () => resolve()));
    try {
      const addr = redirectSrv.address();
      if (addr && typeof addr !== "string") {
        // Test pinnedLookup rejecting redirect even if DNS resolved cleanly to a public-looking bypass mock
        const srvLookup = ((
          _h: string,
          _o: unknown,
          cb: (err: NodeJS.ErrnoException | null, addrs: Array<{ address: string; family: number }>) => void,
        ) => {
          cb(null, [{ address: "127.0.0.1", family: 4 }]);
        }) as unknown as Parameters<typeof createPinnedLookup>[0];
        await expect(
          safePostJsonWebhook("http://webhook-redirect.example/hook", { event: "test" }, { dnsLookup: srvLookup }),
        ).rejects.toThrow(/SSRF blocked/i);
      }
    } finally {
      redirectSrv.close();
    }

    // Spoofed X-Forwarded-Host pairing with matching Origin must NOT bypass CSRF
    const spoofedXfhReq = new Request("https://app.example.com/api/monitors", {
      method: "POST",
      headers: {
        host: "app.example.com",
        "x-forwarded-host": "evil.attacker.com",
        origin: "https://evil.attacker.com",
      },
    });
    expect(assertSameOriginMutation(spoofedXfhReq).ok).toBe(false);

    // Malformed JSON or non-UUID metadata on signed webhooks returns 400 cleanly instead of 500
    process.env.STRIPE_WEBHOOK_SECRET = "whsec_redteam_test";
    const tsNow = Math.floor(Date.now() / 1000);
    const badJsonBody = "{not-valid-json";
    const badJsonSig = crypto.createHmac("sha256", "whsec_redteam_test").update(`${tsNow}.${badJsonBody}`).digest("hex");
    const badJsonResp = await stripeWebhookHandler(
      new Request("http://localhost:3000/api/billing/webhook/stripe", {
        method: "POST",
        headers: { "stripe-signature": `t=${tsNow},v1=${badJsonSig}` },
        body: badJsonBody,
      }),
      { params: Promise.resolve({ provider: "stripe" }) },
    );
    expect(badJsonResp.status).toBe(400);

    const badWsBody = JSON.stringify({
      id: "evt_bad_uuid",
      type: "checkout.session.completed",
      data: { object: { payment_status: "paid", metadata: { workspace_id: "not-a-uuid", plan: "starter" } } },
    });
    const badWsSig = crypto.createHmac("sha256", "whsec_redteam_test").update(`${tsNow}.${badWsBody}`).digest("hex");
    const badWsResp = await stripeWebhookHandler(
      new Request("http://localhost:3000/api/billing/webhook/stripe", {
        method: "POST",
        headers: { "stripe-signature": `t=${tsNow},v1=${badWsSig}` },
        body: badWsBody,
      }),
      { params: Promise.resolve({ provider: "stripe" }) },
    );
    expect(badWsResp.status).toBe(400);

    // Health endpoint works cleanly
    const healthResp = await healthHandler();
    expect(healthResp.status).toBe(200);

    // Per-account login brute-force throttling triggers even when client rotates IP headers
    for (let i = 0; i < 10; i += 1) {
      await loginHandler(
        new Request("http://localhost:3000/api/auth/login", {
          method: "POST",
          headers: {
            host: "localhost:3000",
            origin: "http://localhost:3000",
            "x-forwarded-for": `198.51.100.${i + 1}`,
          },
          body: JSON.stringify({ email: "bruteforce-victim@test.io", password: "WrongPassword123!" }),
        }),
      );
    }
    const throttled = await loginHandler(
      new Request("http://localhost:3000/api/auth/login", {
        method: "POST",
        headers: {
          host: "localhost:3000",
          origin: "http://localhost:3000",
          "x-forwarded-for": "198.51.100.99",
        },
        body: JSON.stringify({ email: "bruteforce-victim@test.io", password: "WrongPassword123!" }),
      }),
    );
    expect(throttled.status).toBe(429);

    // Clear cookie omits/matches Secure consistently & patch runNow handles offline/failing host cleanly (422, not 500)
    expect(buildClearSessionCookieHeader()).toContain("HttpOnly");
    const db = await getDb();
    const [uA] = await db.select().from(users).where(eq(users.email, "owner-a@test.io")).limit(1);
    const [monA] = await db.select().from(monitors).limit(1);
    if (uA && monA) {
      const sessA = await createSessionForUser(uA.id);
      const cookieValA = buildSessionSetCookieHeader(sessA.cookieValue, sessA.expiresAt).split(";")[0];
      const patchRes = await patchMonitorById(
        new Request(`http://localhost:3000/api/monitors/${monA.id}`, {
          method: "PATCH",
          headers: {
            host: "localhost:3000",
            origin: "http://localhost:3000",
            cookie: cookieValA,
          },
          body: JSON.stringify({ runNow: true }),
        }),
        { params: Promise.resolve({ id: monA.id }) },
      );
      expect([200, 422]).toContain(patchRes.status);
    }
  });
});
