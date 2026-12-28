import { NextResponse } from "next/server";
import { z } from "zod";
import { checkRateLimit, extractClientIp } from "@/lib/security/rate-limit";
import { analyzeConversionFunnel } from "@/lib/sentinel/analyze-funnel";
import { validatePublicTargetUrl } from "@/lib/sentinel/ssrf-fetch";

const ScanSchema = z.object({
  url: z.string().trim().min(3).max(512),
});

export async function POST(req: Request) {
  const ip = extractClientIp(req);
  const rl = await checkRateLimit(`scan:${ip}`, 25, 60);
  if (!rl.allowed) {
    return NextResponse.json(
      { error: `Rate limit exceeded. Try again in ${rl.resetInSeconds}s.` },
      { status: 429 },
    );
  }

  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "Invalid JSON payload" }, { status: 400 });
  }

  const parsed = ScanSchema.safeParse(body);
  if (!parsed.success) {
    return NextResponse.json({ error: "Please enter a valid domain or https:// URL" }, { status: 400 });
  }

  try {
    validatePublicTargetUrl(parsed.data.url);
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "URL blocked by security policy" },
      { status: 400 },
    );
  }

  try {
    const result = await analyzeConversionFunnel(parsed.data.url, { timeoutMs: 6000 });
    return NextResponse.json({ ok: true, result });
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "Target site could not be inspected cleanly" },
      { status: 422 },
    );
  }
}
