import crypto from "node:crypto";

export function escapeHtml(raw: string): string {
  return String(raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function normalizeHost(raw: string | null | undefined): string {
  if (!raw) return "";
  return raw.split(",")[0].trim().toLowerCase();
}

function getTrustedHosts(): Set<string> {
  const allow = new Set<string>();
  for (const envUrl of [process.env.NEXT_PUBLIC_APP_URL || "", process.env.URL || "", process.env.DEPLOY_PRIME_URL || ""]) {
    if (!envUrl) continue;
    try {
      allow.add(new URL(envUrl).host.toLowerCase());
    } catch {
      // ignore invalid env URL
    }
  }
  for (const part of (process.env.ALLOWED_APP_HOSTS || "").split(",")) {
    const clean = part.trim().toLowerCase();
    if (clean) allow.add(clean);
  }
  return allow;
}

function resolveAuthoritativeHost(req: Request): string {
  const rawHost = normalizeHost(req.headers.get("host"));
  const xfh = normalizeHost(req.headers.get("x-forwarded-host"));
  if (!xfh || xfh === rawHost) return rawHost;
  // Never trust an arbitrary X-Forwarded-Host header unless explicitly allowlisted
  if (getTrustedHosts().has(xfh)) return xfh;
  return "";
}

export function assertSameOriginMutation(req: Request): { ok: true } | { ok: false; status: number; error: string } {
  const secFetchSite = (req.headers.get("sec-fetch-site") || "").trim().toLowerCase();
  if (secFetchSite === "cross-site") {
    return { ok: false, status: 403, error: "Forbidden cross-site mutation" };
  }

  const host = resolveAuthoritativeHost(req);
  const originHeader = (req.headers.get("origin") || "").trim();
  const refererHeader = (req.headers.get("referer") || "").trim();
  const userAgent = (req.headers.get("user-agent") || "").trim();

  if (originHeader) {
    try {
      const originHost = new URL(originHeader).host.toLowerCase();
      if (!host || originHost !== host) {
        return { ok: false, status: 403, error: "Origin host mismatch" };
      }
      return { ok: true };
    } catch {
      return { ok: false, status: 403, error: "Invalid Origin header" };
    }
  }

  if (refererHeader) {
    try {
      const refHost = new URL(refererHeader).host.toLowerCase();
      if (!host || refHost !== host) {
        return { ok: false, status: 403, error: "Referer host mismatch" };
      }
      return { ok: true };
    } catch {
      return { ok: false, status: 403, error: "Invalid Referer header" };
    }
  }

  // Reject browser-initiated calls omitting both Origin & Referer unless sec-fetch-site proves same-origin
  if (secFetchSite && secFetchSite !== "same-origin") {
    return { ok: false, status: 403, error: "Missing origin on browser mutation" };
  }
  if (/mozilla\//i.test(userAgent) && secFetchSite !== "same-origin") {
    return { ok: false, status: 403, error: "Browser requests must include valid same-origin headers" };
  }

  return { ok: true };
}

export function resolveSafeCheckoutOrigin(req: Request): { ok: true; origin: string } | { ok: false; status: number; error: string } {
  const configuredAppUrl = (process.env.NEXT_PUBLIC_APP_URL || "").trim();
  const allowHosts = new Set<string>(["localhost:3000", "127.0.0.1:3000", ...getTrustedHosts()]);

  const reqHost = resolveAuthoritativeHost(req);
  if (reqHost && allowHosts.has(reqHost)) {
    const isLocalHost = reqHost.startsWith("localhost:") || reqHost.startsWith("127.0.0.1:");
    const proto = isLocalHost
      ? "http"
      : process.env.NODE_ENV === "production"
        ? "https"
        : normalizeHost(req.headers.get("x-forwarded-proto")) === "http"
          ? "http"
          : "https";
    return { ok: true, origin: `${proto}://${reqHost}` };
  }

  if (configuredAppUrl) {
    try {
      const parsed = new URL(configuredAppUrl);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        if (reqHost && !allowHosts.has(reqHost)) {
          return { ok: false, status: 400, error: "Untrusted Host header rejected" };
        }
        return { ok: true, origin: parsed.origin };
      }
    } catch {
      // fall through
    }
  }

  return { ok: false, status: 400, error: "Untrusted Host header for checkout redirect" };
}

export function verifyTimingSafeSecret(provided: string | null | undefined, expected: string | null | undefined): boolean {
  if (!provided || !expected) return false;
  const a = crypto.createHash("sha256").update(provided).digest();
  const b = crypto.createHash("sha256").update(expected).digest();
  return crypto.timingSafeEqual(a, b);
}
