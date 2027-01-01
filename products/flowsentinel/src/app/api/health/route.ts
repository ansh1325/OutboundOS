import { NextResponse } from "next/server";
import { sql } from "drizzle-orm";
import { getDb } from "@/db";

export async function GET() {
  try {
    const db = await getDb();
    await db.execute(sql`SELECT 1;`);
    return NextResponse.json(
      { ok: true, service: "flowsentinel", timestamp: new Date().toISOString() },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch (err) {
    console.error("[HEALTH] Database connectivity error:", err instanceof Error ? err.message : String(err));
    return NextResponse.json(
      { ok: false, error: "Database temporarily unavailable" },
      { status: 503, headers: { "Cache-Control": "no-store" } },
    );
  }
}
