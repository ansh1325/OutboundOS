import net from "node:net";
import { sql } from "drizzle-orm";
import { getDb } from "@/db";

export function extractClientIp(req: Request): string {
  // Only trust edge proxy headers when deployed behind known reverse proxy / explicit config
  const trustProxy =
    process.env.TRUST_PROXY_HEADERS === "1" ||
    process.env.VERCEL === "1" ||
    process.env.NETLIFY === "true" ||
    Boolean(process.env.CF_PAGES);

  if (trustProxy) {
    const trustedSingleHeaders = ["cf-connecting-ip", "x-nf-client-connection-ip", "x-vercel-forwarded-for", "x-real-ip"];
    for (const h of trustedSingleHeaders) {
      const candidate = (req.headers.get(h) || "").split(",")[0].trim();
      if (candidate && net.isIP(candidate) !== 0) {
        return candidate;
      }
    }
    // Use rightmost non-private hop from x-forwarded-for to resist left-side header injection
    const xffParts = (req.headers.get("x-forwarded-for") || "")
      .split(",")
      .map((s) => s.trim())
      .filter((s) => net.isIP(s) !== 0);
    if (xffParts.length > 0) {
      return xffParts[xffParts.length - 1];
    }
  }
  const hostFallback = (req.headers.get("x-real-ip") || "").trim();
  if (process.env.TRUST_PROXY_HEADERS === "1" && net.isIP(hostFallback) !== 0) {
    return hostFallback;
  }
  return "127.0.0.1";
}

export async function checkRateLimit(
  bucketKey: string,
  limit: number = 20,
  windowSeconds: number = 60,
): Promise<{ allowed: boolean; remaining: number; resetInSeconds: number }> {
  const nowSec = Math.floor(Date.now() / 1000);
  const windowIdx = Math.floor(nowSec / windowSeconds);
  const windowStart = String(windowIdx * windowSeconds);
  const resetInSeconds = (windowIdx + 1) * windowSeconds - nowSec;

  const upstashUrl = (process.env.UPSTASH_REDIS_REST_URL || "").trim();
  const upstashToken = (process.env.UPSTASH_REDIS_REST_TOKEN || "").trim();
  if (upstashUrl && upstashToken) {
    const key = `rl:${bucketKey}:${windowStart}`;
    try {
      const resp = await fetch(`${upstashUrl}/pipeline`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${upstashToken}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify([
          ["INCR", key],
          ["EXPIRE", key, String(windowSeconds + 5), "NX"],
        ]),
      });
      if (resp.ok) {
        const data = (await resp.json()) as Array<{ result?: number }>;
        const current = Number(data?.[0]?.result ?? 1);
        return {
          allowed: current <= limit,
          remaining: Math.max(0, limit - current),
          resetInSeconds,
        };
      }
    } catch {
      // Fall through cleanly to atomic Postgres bucket upsert
    }
  }

  const db = await getDb();
  const result = await db.execute(sql`
    INSERT INTO rate_limit_buckets (bucket_key, window_start, count)
    VALUES (${bucketKey}, ${windowStart}, 1)
    ON CONFLICT (bucket_key, window_start)
    DO UPDATE SET count = rate_limit_buckets.count + 1
    RETURNING count;
  `);

  const rows = (result as unknown as { rows?: Array<{ count?: number }> }).rows || [];
  const count = Number(rows[0]?.count ?? 1);
  // Opportunistically prune old rate-limit windows (~2% probability) so DB never grows unboundedly
  if (nowSec % 50 === 0) {
    const pruneBefore = String((windowIdx - 5) * windowSeconds);
    void db.execute(sql`DELETE FROM rate_limit_buckets WHERE window_start < ${pruneBefore};`).catch(() => undefined);
  }
  return {
    allowed: count <= limit,
    remaining: Math.max(0, limit - count),
    resetInSeconds,
  };
}
