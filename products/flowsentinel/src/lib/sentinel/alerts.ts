import { eq, and } from "drizzle-orm";
import nodemailer from "nodemailer";
import { getDb } from "@/db";
import { alertChannels } from "@/db/schema";
import { escapeHtml } from "@/lib/security/origin";
import { validatePublicTargetUrl } from "./ssrf-fetch";

export async function dispatchIncidentAlerts(params: {
  workspaceId: string;
  monitorName: string;
  targetUrl: string;
  status: string;
  summaryText: string;
  reportUrl?: string;
}): Promise<number> {
  const db = await getDb();
  const channels = await db
    .select()
    .from(alertChannels)
    .where(and(eq(alertChannels.workspaceId, params.workspaceId), eq(alertChannels.isEnabled, true)));

  let sentCount = 0;
  const textBody = [
    `[FlowSentinel Alert] ${params.monitorName} is ${params.status.toUpperCase()}`,
    `Target: ${params.targetUrl}`,
    `Summary: ${params.summaryText}`,
    params.reportUrl ? `Report: ${params.reportUrl}` : "",
  ]
    .filter(Boolean)
    .join("\n");

  for (const ch of channels) {
    try {
      if (ch.channelType === "slack" || ch.channelType === "discord" || ch.channelType === "webhook") {
        const destUrl = validatePublicTargetUrl(ch.destination).toString();
        const payload =
          ch.channelType === "discord"
            ? { content: textBody }
            : ch.channelType === "slack"
              ? { text: textBody }
              : {
                  event: "monitor.incident",
                  monitorName: params.monitorName,
                  targetUrl: params.targetUrl,
                  status: params.status,
                  summary: params.summaryText,
                };
        const resp = await fetch(destUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (resp.ok) sentCount += 1;
      } else if (ch.channelType === "telegram" && process.env.TELEGRAM_BOT_TOKEN) {
        const chatId = ch.destination.trim();
        const resp = await fetch(`https://api.telegram.org/bot${process.env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            chat_id: chatId,
            text: textBody,
            disable_web_page_preview: true,
          }),
        });
        if (resp.ok) sentCount += 1;
      } else if (ch.channelType === "email" && process.env.SMTP_HOST && process.env.SMTP_USER && process.env.SMTP_PASS) {
        const transporter = nodemailer.createTransport({
          host: process.env.SMTP_HOST,
          port: Number(process.env.SMTP_PORT || 587),
          secure: Number(process.env.SMTP_PORT || 587) === 465,
          auth: { user: process.env.SMTP_USER, pass: process.env.SMTP_PASS },
        });
        await transporter.sendMail({
          from: process.env.SMTP_FROM || process.env.SMTP_USER,
          to: ch.destination.trim(),
          subject: `[FlowSentinel] ${params.monitorName}: ${params.status}`,
          text: textBody,
          html: `<p><strong>${escapeHtml(params.monitorName)}</strong> status: ${escapeHtml(params.status)}</p><p>${escapeHtml(params.summaryText)}</p>`,
        });
        sentCount += 1;
      }
    } catch {
      // Never block remaining alert channels if one fails
    }
  }
  return sentCount;
}
