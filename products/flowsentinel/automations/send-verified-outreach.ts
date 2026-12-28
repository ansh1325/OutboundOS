import dns from "node:dns/promises";
import fs from "node:fs";
import path from "node:path";
import nodemailer from "nodemailer";

interface VerifiedLead {
  companyName: string;
  email: string;
  domain: string;
  website: string;
  hook: string;
  verificationTier: "mx_plus_http" | "smtp_verified";
}

interface OutreachStateEntry {
  email: string;
  touch: number;
  lastSentAt: string;
  optedOut?: boolean;
}

const DRY_RUN = process.argv.includes("--dry-run");
const WARMUP_SCHEDULE: Record<number, number> = { 1: 5, 4: 15, 8: 25, 11: 30 };

function getWarmupCap(dayNum: number): number {
  let cap = 5;
  for (const [minDay, lim] of Object.entries(WARMUP_SCHEDULE)) {
    if (dayNum >= Number(minDay)) cap = lim;
  }
  return Math.min(30, cap);
}

async function checkSenderDns(senderDomain: string): Promise<{ ok: boolean; reason: string }> {
  if (!senderDomain) return { ok: false, reason: "Missing sender domain" };
  try {
    const [txt, dmarc] = await Promise.all([
      dns.resolveTxt(senderDomain).catch(() => []),
      dns.resolveTxt(`_dmarc.${senderDomain}`).catch(() => []),
    ]);
    const hasSpf = txt.some((parts) => /v=spf1/i.test(parts.join("")));
    const hasDmarc = dmarc.some((parts) => /v=dmarc1/i.test(parts.join("")));
    if (!hasSpf || !hasDmarc) {
      return { ok: false, reason: `Sender ${senderDomain} missing ${!hasSpf ? "SPF" : ""} ${!hasDmarc ? "DMARC" : ""}`.trim() };
    }
    return { ok: true, reason: "SPF + DMARC verified" };
  } catch (err) {
    return { ok: false, reason: err instanceof Error ? err.message : "DNS check failed" };
  }
}

function buildTouchCopy(lead: VerifiedLead, touch: number, appUrl: string): { subject: string; body: string } {
  const preUrl = `${appUrl}/?url=${encodeURIComponent(lead.website)}`;
  const co = lead.companyName || lead.domain;
  if (touch === 1) {
    return {
      subject: `${co.toLowerCase()} conversion form check`,
      body: [
        `Hi ${co} team,`,
        "",
        `I checked ${lead.domain} — ${lead.hook}. Standard 200 OK ping tools keep reporting green even when a form action, booking script, or DMARC record drops incoming leads quietly.`,
        "",
        `Nothing touches your live site or existing stack — the check reads public markup only. Worth me sharing what our 20-second diagnostic flagged for ${lead.domain}?`,
        "",
        "Reply STOP anytime if not relevant.",
      ].join("\n"),
    };
  }
  if (touch === 2) {
    return {
      subject: `re: ${co.toLowerCase()} conversion form check`,
      body: [
        `Quick follow-up on ${lead.domain} — here is the direct pre-loaded live diagnostic link so you can inspect the exact HTTP, form, and DNS checks yourself in 20 seconds (no signup needed):`,
        preUrl,
        "",
        "If anything looks useful, you can keep 1 URL monitored free or set 15-min Slack/Telegram alerts.",
        "",
        "Reply STOP anytime to opt out.",
      ].join("\n"),
    };
  }
  return {
    subject: `closing loop on ${co.toLowerCase()}`,
    body: [
      `Final quick note on ${lead.domain} — keeping ${preUrl} here if you ever want automatic form, checkout, and SPF/DMARC monitoring after deploys without Datadog/Pingdom per-run billing.`,
      "",
      "Wish your team a great week.",
      "",
      "Reply STOP anytime if not relevant.",
    ].join("\n"),
  };
}

async function main() {
  const leadsPath = path.resolve("leads/verified_leads_1000.json");
  const logPath = path.resolve("leads/outreach_log.json");
  const optOutPath = path.resolve("leads/opt_out_list.json");

  const appUrl = (process.env.NEXT_PUBLIC_APP_URL || "https://flowsentinel.io").replace(/\/$/, "");
  const senderEmail = (process.env.SMTP_USER || "").trim();
  const senderDomain = senderEmail.includes("@") ? senderEmail.split("@")[1] : "";

  if (!DRY_RUN) {
    const dnsStatus = await checkSenderDns(senderDomain);
    if (!dnsStatus.ok) {
      console.error(`[ABORT] Refusing live cold email send: ${dnsStatus.reason}`);
      process.exit(1);
    }
  }

  const leads: VerifiedLead[] = fs.existsSync(leadsPath)
    ? JSON.parse(fs.readFileSync(leadsPath, "utf8"))
    : [
        {
          companyName: "Sample Funnel Co",
          email: "founder@sample-funnel.example",
          domain: "sample-funnel.example",
          website: "https://sample-funnel.example",
          hook: "verified HTTP 200 entry page with lead capture markup and DNS check",
          verificationTier: "mx_plus_http",
        },
      ];

  const optOutSet = new Set<string>(
    fs.existsSync(optOutPath) ? JSON.parse(fs.readFileSync(optOutPath, "utf8")) : [],
  );
  const logMap: Record<string, OutreachStateEntry> = fs.existsSync(logPath)
    ? JSON.parse(fs.readFileSync(logPath, "utf8"))
    : {};

  const warmupDay = Math.max(1, Number(process.env.WARMUP_DAY || 1));
  const dailyCap = getWarmupCap(warmupDay);
  const now = Date.now();
  let processed = 0;

  for (const lead of leads) {
    if (processed >= dailyCap) break;
    const em = lead.email.toLowerCase();
    if (optOutSet.has(em)) continue;

    const prev = logMap[em];
    let nextTouch = 1;
    if (prev) {
      if (prev.optedOut || prev.touch >= 3) continue;
      const daysSince = (now - Date.parse(prev.lastSentAt)) / 86_400_000;
      const requiredDays = prev.touch === 1 ? 3 : 4;
      if (daysSince < requiredDays) continue;
      nextTouch = prev.touch + 1;
    }

    const msg = buildTouchCopy(lead, nextTouch, appUrl);
    if (DRY_RUN) {
      console.log(`[DRY-RUN] Touch ${nextTouch}/3 -> ${em} | Subject: "${msg.subject}"`);
    } else if (process.env.SMTP_HOST && process.env.SMTP_USER && process.env.SMTP_PASS) {
      const transporter = nodemailer.createTransport({
        host: process.env.SMTP_HOST,
        port: Number(process.env.SMTP_PORT || 587),
        secure: Number(process.env.SMTP_PORT || 587) === 465,
        auth: { user: process.env.SMTP_USER, pass: process.env.SMTP_PASS },
      });
      await transporter.sendMail({
        from: process.env.SMTP_FROM || senderEmail,
        to: em,
        subject: msg.subject,
        text: msg.body,
      });
      logMap[em] = { email: em, touch: nextTouch, lastSentAt: new Date().toISOString() };
      fs.mkdirSync(path.dirname(logPath), { recursive: true });
      fs.writeFileSync(logPath, JSON.stringify(logMap, null, 2));
    }
    processed += 1;
  }

  console.log(`[Outreach] Completed run (dryRun=${DRY_RUN}, warmupDay=${warmupDay}, cap=${dailyCap}, queued=${processed}).`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
