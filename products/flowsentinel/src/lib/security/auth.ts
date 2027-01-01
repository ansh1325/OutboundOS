import crypto from "node:crypto";
import { promisify } from "node:util";
import { asc, eq, gt, lt, and } from "drizzle-orm";
import { cookies } from "next/headers";
import { getDb } from "@/db";
import { sessions, users, workspaceMembers, workspaces } from "@/db/schema";

const scryptAsync = promisify(crypto.scrypt) as (
  password: string | Buffer,
  salt: string | Buffer,
  keylen: number,
  options?: crypto.ScryptOptions,
) => Promise<Buffer>;

const COOKIE_NAME = "fs_session";
const SESSION_DAYS = 14;

function getAuthSecret(): string {
  const envSecret = (process.env.AUTH_SECRET || "").trim();
  if (envSecret) return envSecret;
  if (process.env.NODE_ENV === "production" && process.env.ALLOW_DEV_SECRET_FALLBACK !== "1") {
    throw new Error("AUTH_SECRET is required in production.");
  }
  return "flowsentinel-local-dev-secret-change-in-prod";
}

export async function hashPassword(password: string): Promise<string> {
  const salt = crypto.randomBytes(16).toString("hex");
  const derived = await scryptAsync(password, salt, 64, { N: 16384, r: 8, p: 1 });
  return `${salt}:${derived.toString("hex")}`;
}

const DUMMY_PASSWORD_HASH =
  "00000000000000000000000000000000:00000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000";

export async function verifyPassword(password: string, storedHash: string | null | undefined): Promise<boolean> {
  const parts = String(storedHash || DUMMY_PASSWORD_HASH).split(":");
  if (parts.length !== 2) return false;
  const [salt, hexHash] = parts;
  if (!salt || !hexHash) return false;
  const expected = Buffer.from(hexHash, "hex");
  const actual = await scryptAsync(password, salt, 64, { N: 16384, r: 8, p: 1 });
  if (expected.length !== actual.length) return false;
  return crypto.timingSafeEqual(expected, actual);
}

export async function verifyDummyPasswordWork(password: string): Promise<void> {
  await verifyPassword(password, DUMMY_PASSWORD_HASH);
}

function hashSessionToken(token: string): string {
  return crypto.createHash("sha256").update(token).digest("hex");
}

function signCookieValue(rawToken: string): string {
  const sig = crypto.createHmac("sha256", getAuthSecret()).update(rawToken).digest("hex");
  return `${rawToken}.${sig}`;
}

function verifySignedCookie(cookieVal: string): string | null {
  const dot = cookieVal.lastIndexOf(".");
  if (dot <= 0) return null;
  const rawToken = cookieVal.slice(0, dot);
  const sig = cookieVal.slice(dot + 1);
  const expected = crypto.createHmac("sha256", getAuthSecret()).update(rawToken).digest("hex");
  const a = Buffer.from(sig, "utf8");
  const b = Buffer.from(expected, "utf8");
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) return null;
  return rawToken;
}

export async function createSessionForUser(userId: string): Promise<{ cookieValue: string; expiresAt: Date }> {
  const db = await getDb();
  const rawToken = crypto.randomBytes(32).toString("hex");
  const tokenHash = hashSessionToken(rawToken);
  const expiresAt = new Date(Date.now() + SESSION_DAYS * 86400 * 1000);
  await db.delete(sessions).where(lt(sessions.expiresAt, new Date())).catch(() => undefined);
  await db.insert(sessions).values({
    userId,
    tokenHash,
    expiresAt,
  });
  return { cookieValue: signCookieValue(rawToken), expiresAt };
}

export async function revokeSessionFromCookie(cookieVal: string | undefined): Promise<void> {
  if (!cookieVal) return;
  const rawToken = verifySignedCookie(cookieVal);
  if (!rawToken) return;
  const db = await getDb();
  await db.delete(sessions).where(eq(sessions.tokenHash, hashSessionToken(rawToken)));
}

export interface AuthContext {
  userId: string;
  email: string;
  name: string;
  workspaceId: string;
  workspaceName: string;
  plan: string;
  maxMonitors: number;
  whiteLabel: boolean;
}

export async function resolveAuthFromCookieValue(cookieVal: string | undefined): Promise<AuthContext | null> {
  if (!cookieVal) return null;
  const rawToken = verifySignedCookie(cookieVal);
  if (!rawToken) return null;

  const db = await getDb();
  const tokenHash = hashSessionToken(rawToken);
  const now = new Date();
  const sessRows = await db
    .select({
      userId: sessions.userId,
      email: users.email,
      name: users.name,
    })
    .from(sessions)
    .innerJoin(users, eq(sessions.userId, users.id))
    .where(and(eq(sessions.tokenHash, tokenHash), gt(sessions.expiresAt, now)))
    .limit(1);

  const sess = sessRows[0];
  if (!sess) return null;

  // Deterministic tenant context resolution via oldest workspace membership
  const memberRows = await db
    .select({
      workspaceId: workspaces.id,
      workspaceName: workspaces.name,
      plan: workspaces.plan,
      maxMonitors: workspaces.maxMonitors,
      whiteLabel: workspaces.whiteLabel,
    })
    .from(workspaceMembers)
    .innerJoin(workspaces, eq(workspaceMembers.workspaceId, workspaces.id))
    .where(eq(workspaceMembers.userId, sess.userId))
    .orderBy(asc(workspaceMembers.createdAt))
    .limit(1);

  const ws = memberRows[0];
  if (!ws) return null;

  return {
    userId: sess.userId,
    email: sess.email,
    name: sess.name,
    workspaceId: ws.workspaceId,
    workspaceName: ws.workspaceName,
    plan: ws.plan,
    maxMonitors: ws.maxMonitors,
    whiteLabel: ws.whiteLabel,
  };
}

export async function getCurrentAuth(): Promise<AuthContext | null> {
  const store = await cookies();
  const val = store.get(COOKIE_NAME)?.value;
  return resolveAuthFromCookieValue(val);
}

export function buildSessionSetCookieHeader(cookieValue: string, expiresAt: Date): string {
  const isProd = process.env.NODE_ENV === "production";
  const parts = [
    `${COOKIE_NAME}=${cookieValue}`,
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
    `Expires=${expiresAt.toUTCString()}`,
  ];
  if (isProd) parts.push("Secure");
  return parts.join("; ");
}

export function buildClearSessionCookieHeader(): string {
  const isProd = process.env.NODE_ENV === "production";
  const parts = [
    `${COOKIE_NAME}=`,
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
    "Expires=Thu, 01 Jan 1970 00:00:00 GMT",
  ];
  if (isProd) parts.push("Secure");
  return parts.join("; ");
}

export function getSessionCookieFromRequest(req: Request): string | undefined {
  const header = req.headers.get("cookie") || "";
  for (const seg of header.split(";")) {
    const idx = seg.indexOf("=");
    if (idx <= 0) continue;
    const k = seg.slice(0, idx).trim();
    if (k === COOKIE_NAME) return seg.slice(idx + 1).trim();
  }
  return undefined;
}
