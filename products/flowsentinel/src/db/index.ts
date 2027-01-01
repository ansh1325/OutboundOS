import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { Pool as NeonPool, neonConfig } from "@neondatabase/serverless";
import { drizzle as drizzleNeon } from "drizzle-orm/neon-serverless";
import { drizzle as drizzlePg } from "drizzle-orm/node-postgres";
import { sql } from "drizzle-orm";
import { Pool as PgPool } from "pg";
import * as schema from "./schema";

type AnyDb = ReturnType<typeof drizzlePg<typeof schema>>;

let cachedDb: AnyDb | null = null;
let initPromise: Promise<AnyDb> | null = null;
let schemaPromise: Promise<void> | null = null;

function isNeonUrl(url: string): boolean {
  return /neon\.tech/i.test(url) || process.env.USE_NEON_POOL === "1";
}

function resolveDbDriver(): Promise<AnyDb> {
  if (initPromise) return initPromise;

  initPromise = (async () => {
    const dbUrl = (process.env.DATABASE_URL || "").trim();
    if (!dbUrl && process.env.NODE_ENV === "production" && process.env.ALLOW_PGLITE_IN_PROD !== "1") {
      throw new Error("DATABASE_URL is required in production (refusing in-memory fallback).");
    }

    if (dbUrl) {
      if (isNeonUrl(dbUrl)) {
        if (typeof globalThis.WebSocket === "undefined") {
          // Neon Pool over HTTP/fetch works in Node >=22 or optional ws fallback
          neonConfig.fetchConnectionCache = true;
        }
        const pool = new NeonPool({ connectionString: dbUrl });
        cachedDb = drizzleNeon(pool, { schema }) as unknown as AnyDb;
        return cachedDb;
      }
      const pool = new PgPool({ connectionString: dbUrl, max: 10 });
      cachedDb = drizzlePg(pool, { schema });
      return cachedDb;
    }

    // Lazy PGlite local dev/test database (never eagerly initialized during Next static worker startup)
    const { PGlite } = await import("@electric-sql/pglite");
    const { drizzle: drizzlePglite } = await import("drizzle-orm/pglite");
    const dataDir = process.env.PGLITE_DIR || path.join(process.cwd(), ".pglite", "flowsentinel");
    if (process.env.PGLITE_MEMORY !== "1") {
      fs.mkdirSync(dataDir, { recursive: true });
    }
    const client = process.env.PGLITE_MEMORY === "1" ? new PGlite() : new PGlite(dataDir);
    cachedDb = drizzlePglite(client, { schema }) as unknown as AnyDb;
    return cachedDb;
  })();

  return initPromise;
}

export const db: AnyDb = new Proxy({} as AnyDb, {
  get(_target, prop) {
    if (!cachedDb) {
      throw new Error("Call getDb() before synchronous db access (lazy init for build isolation).");
    }
    const val = (cachedDb as unknown as Record<PropertyKey, unknown>)[prop];
    return typeof val === "function" ? val.bind(cachedDb) : val;
  },
});

export async function getDb(): Promise<AnyDb> {
  const database = await resolveDbDriver();
  if (!schemaPromise) {
    schemaPromise = ensureSchema(database).catch((err) => {
      schemaPromise = null;
      throw err;
    });
  }
  await schemaPromise;
  return database;
}

export function resetDbForTests(): void {
  cachedDb = null;
  initPromise = null;
  schemaPromise = null;
}

export async function ensureSchema(database: AnyDb): Promise<void> {
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS users (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      email TEXT NOT NULL UNIQUE,
      name TEXT NOT NULL,
      password_hash TEXT NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS workspaces (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      name TEXT NOT NULL,
      plan TEXT NOT NULL DEFAULT 'free',
      max_monitors INTEGER NOT NULL DEFAULT 1,
      check_interval_minutes INTEGER NOT NULL DEFAULT 1440,
      white_label BOOLEAN NOT NULL DEFAULT FALSE,
      billing_customer_id TEXT,
      billing_subscription_id TEXT,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS workspace_members (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      role TEXT NOT NULL DEFAULT 'owner',
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(
    sql`CREATE UNIQUE INDEX IF NOT EXISTS wm_workspace_user_idx ON workspace_members (workspace_id, user_id);`,
  );
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS sessions (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      token_hash TEXT NOT NULL UNIQUE,
      expires_at TIMESTAMPTZ NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS monitors (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      name TEXT NOT NULL,
      target_url TEXT NOT NULL,
      flow_type TEXT NOT NULL DEFAULT 'lead_form',
      check_dns_auth BOOLEAN NOT NULL DEFAULT TRUE,
      is_active BOOLEAN NOT NULL DEFAULT TRUE,
      public_report_slug TEXT NOT NULL UNIQUE,
      last_status TEXT NOT NULL DEFAULT 'pending',
      last_latency_ms INTEGER NOT NULL DEFAULT 0,
      last_summary TEXT NOT NULL DEFAULT '',
      last_checked_at TIMESTAMPTZ,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS check_runs (
      id SERIAL PRIMARY KEY,
      workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      monitor_id UUID NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
      status TEXT NOT NULL,
      http_code INTEGER NOT NULL DEFAULT 0,
      latency_ms INTEGER NOT NULL DEFAULT 0,
      forms_detected INTEGER NOT NULL DEFAULT 0,
      booking_widgets_json TEXT NOT NULL DEFAULT '[]',
      checkout_signals_json TEXT NOT NULL DEFAULT '[]',
      dns_auth_json TEXT NOT NULL DEFAULT '{}',
      findings_json TEXT NOT NULL DEFAULT '[]',
      alert_dispatched BOOLEAN NOT NULL DEFAULT FALSE,
      checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS audit_ledger (
      id SERIAL PRIMARY KEY,
      workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      event_type TEXT NOT NULL,
      payload_json TEXT NOT NULL,
      prev_hash TEXT NOT NULL,
      event_hash TEXT NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS alert_channels (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
      channel_type TEXT NOT NULL,
      destination TEXT NOT NULL,
      is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
      created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS processed_payment_events (
      event_id TEXT PRIMARY KEY,
      provider TEXT NOT NULL,
      workspace_id UUID,
      processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
  `);
  await database.execute(sql`
    CREATE TABLE IF NOT EXISTS rate_limit_buckets (
      bucket_key TEXT NOT NULL,
      window_start TEXT NOT NULL,
      count INTEGER NOT NULL DEFAULT 1,
      PRIMARY KEY (bucket_key, window_start)
    );
  `);
  await database.execute(sql`CREATE INDEX IF NOT EXISTS monitors_ws_checked_idx ON monitors (workspace_id, is_active, last_checked_at);`);
  await database.execute(sql`CREATE INDEX IF NOT EXISTS check_runs_mon_checked_idx ON check_runs (monitor_id, checked_at DESC);`);
  await database.execute(sql`CREATE INDEX IF NOT EXISTS sessions_expires_idx ON sessions (expires_at);`);
  await database.execute(sql`CREATE INDEX IF NOT EXISTS rate_limit_window_idx ON rate_limit_buckets (window_start);`);
}

export async function acquireWorkspaceLock(tx: AnyDb, workspaceId: string): Promise<void> {
  const digest = crypto.createHash("sha256").update(workspaceId).digest();
  const k1 = digest.readInt32BE(0);
  const k2 = digest.readInt32BE(4);
  await tx.execute(sql`SELECT pg_advisory_xact_lock(${k1}, ${k2});`);
}
