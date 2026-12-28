import net from "node:net";
import { sql } from "drizzle-orm";
import { getDb } from "@/db";

export function extractClientIp(req: Request): string {
  const trustedSingleHeaders = ["cf-connecting-ip", "x-vercel-forwarded-for", "x-real-ip"];
  for (const h of trustedSingleHeaders) {
    const candidate = (req.headers.get(h) || "").split(",")[0].trim();
    if (candidate && net.isIP(candidate) !== 0) {
      return candidate;
    }
  }
  const xff = (req.headers.get("x-forwarded-for") || "").split(",")[0].trim();
  if (xff && net.isIP(xff) !== 0) {
    return xff;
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
  return {
    allowed: count <= limit,
    remaining: Math.max(0, limit - count),
    resetInSeconds,
  };
}
