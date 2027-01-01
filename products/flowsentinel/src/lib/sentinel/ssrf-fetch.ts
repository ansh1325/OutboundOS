import dns from "node:dns";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import type tls from "node:tls";

const BLOCKED_HOSTNAMES = new Set([
  "localhost",
  "localhost.localdomain",
  "metadata.google.internal",
  "metadata",
  "169.254.169.254",
  "100.100.100.200",
]);

function ipv4ToInt(ip: string): number {
  const parts = ip.split(".").map((n) => Number(n));
  return ((parts[0] << 24) >>> 0) + (parts[1] << 16) + (parts[2] << 8) + parts[3];
}

function stripBrackets(raw: string): string {
  const s = (raw || "").trim().toLowerCase();
  if (s.startsWith("[") && s.endsWith("]")) {
    return s.slice(1, -1);
  }
  return s;
}

function expandIpv6Hextets(rawIp: string): number[] | null {
  const clean = stripBrackets(rawIp).split("%")[0];
  let work = clean;
  // Convert trailing embedded IPv4 a.b.c.d (e.g., ::ffff:127.0.0.1) to two 16-bit words
  const lastColon = work.lastIndexOf(":");
  if (lastColon !== -1 && work.includes(".")) {
    const tail = work.slice(lastColon + 1);
    if (net.isIPv4(tail)) {
      const iv4 = ipv4ToInt(tail);
      const hi = (iv4 >>> 16) & 0xffff;
      const lo = iv4 & 0xffff;
      work = `${work.slice(0, lastColon + 1)}${hi.toString(16)}:${lo.toString(16)}`;
    }
  }
  const halves = work.split("::");
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(":").filter(Boolean) : [];
  const right = halves[1] ? halves[1].split(":").filter(Boolean) : [];
  if (halves.length === 1 && left.length !== 8) return null;
  const missing = 8 - (left.length + right.length);
  if (halves.length === 2 && missing < 0) return null;
  const full = halves.length === 2 ? [...left, ...Array(missing).fill("0"), ...right] : left;
  if (full.length !== 8) return null;
  const words = full.map((h) => (/^[0-9a-f]{1,4}$/i.test(h) ? parseInt(h, 16) : -1));
  if (words.some((w) => w < 0 || w > 0xffff)) return null;
  return words;
}

function isBlockedIpv4Int(val: number): boolean {
  const ranges: Array<[number, number]> = [
    [0x00000000, 0x00ffffff], // 0.0.0.0/8
    [0x0a000000, 0x0affffff], // 10.0.0.0/8
    [0x64400000, 0x647fffff], // 100.64.0.0/10 (CGNAT)
    [0x7f000000, 0x7fffffff], // 127.0.0.0/8 (loopback)
    [0xa9fe0000, 0xa9feffff], // 169.254.0.0/16 (link-local / metadata)
    [0xac100000, 0xac1fffff], // 172.16.0.0/12
    [0xc0000000, 0xc00000ff], // 192.0.0.0/24
    [0xc0000200, 0xc00002ff], // 192.0.2.0/24 (TEST-NET-1)
    [0xc0a80000, 0xc0a8ffff], // 192.168.0.0/16
    [0xc6120000, 0xc613ffff], // 198.18.0.0/15
    [0xc6336400, 0xc63364ff], // 198.51.100.0/24
    [0xcb007100, 0xcb0071ff], // 203.0.113.0/24
    [0xe0000000, 0xffffffff], // 224.0.0.0/4+ multicast & reserved
  ];
  return ranges.some(([lo, hi]) => val >= lo && val <= hi);
}

export function isBlockedIpAddress(rawIp: string): boolean {
  const ip = stripBrackets(rawIp).split("%")[0];
  const ver = net.isIP(ip);
  if (ver === 0) return true;

  if (ver === 6) {
    const words = expandIpv6Hextets(ip);
    if (!words) return true;
    const isAllZero = words.slice(0, 7).every((w) => w === 0);
    if (isAllZero && (words[7] === 0 || words[7] === 1)) return true; // :: and ::1
    // IPv4-mapped ::ffff:0:0/96 or IPv4-compatible ::/96 or NAT64 64:ff9b::/96
    const isV4Mapped = words[0] === 0 && words[1] === 0 && words[2] === 0 && words[3] === 0 && words[4] === 0 && (words[5] === 0xffff || words[5] === 0);
    const isNat64 = words[0] === 0x0064 && words[1] === 0xff9b && words[2] === 0 && words[3] === 0 && words[4] === 0 && words[5] === 0;
    if (isV4Mapped || isNat64) {
      const embeddedV4 = ((words[6] << 16) >>> 0) + words[7];
      return isBlockedIpv4Int(embeddedV4);
    }
    if ((words[0] & 0xfe00) === 0xfc00) return true; // ULA fc00::/7
    if ((words[0] & 0xffc0) === 0xfe80) return true; // link-local fe80::/10
    if ((words[0] & 0xffc0) === 0xfec0) return true; // deprecated site-local fec0::/10
    if ((words[0] & 0xff00) === 0xff00) return true; // multicast ff00::/8
    if (words[0] === 0x0100 && words[1] === 0 && words[2] === 0 && words[3] === 0) return true; // 100::/64 discard
    if (words[0] === 0x2001 && words[1] === 0x0db8) return true; // 2001:db8::/32 documentation
    if (words[0] === 0x2002) return true; // 6to4 IPv4-embedded tunnel (2002::/16)
    if (words[0] === 0x2001 && words[1] === 0x0000) return true; // Teredo tunnel (2001::/32)
    if (words[0] === 0x0064 && words[1] === 0xff9b && words[2] === 0x0001) return true; // NAT64 local-use (64:ff9b:1::/48)
    return false;
  }

  return isBlockedIpv4Int(ipv4ToInt(ip));
}

export function validatePublicTargetUrl(rawUrl: string): URL {
  let candidate = (rawUrl || "").trim();
  if (/^[a-z][a-z0-9+.-]*:/i.test(candidate) && !/^https?:\/\//i.test(candidate)) {
    throw new Error("Only http:// and https:// URLs are allowed");
  }
  if (!/^https?:\/\//i.test(candidate)) {
    candidate = `https://${candidate}`;
  }
  const parsed = new URL(candidate);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Only http:// and https:// URLs are allowed");
  }
  if (parsed.username || parsed.password) {
    throw new Error("Embedded credentials in URL are rejected");
  }
  if (parsed.port && parsed.port !== "80" && parsed.port !== "443") {
    throw new Error("Custom non-standard ports are blocked");
  }
  // Strip trailing DNS root dot (e.g. localhost.) and IPv6 brackets (e.g. [::1]) before checking
  const bareHost = stripBrackets(parsed.hostname.toLowerCase()).replace(/\.+$/, "");
  if (
    !bareHost ||
    BLOCKED_HOSTNAMES.has(bareHost) ||
    bareHost.endsWith(".local") ||
    bareHost.endsWith(".internal") ||
    bareHost.endsWith(".localhost") ||
    bareHost.endsWith(".arpa")
  ) {
    throw new Error("Internal or local hostnames are blocked");
  }
  if (net.isIP(bareHost) !== 0 && isBlockedIpAddress(bareHost)) {
    throw new Error("Private or reserved IP targets are blocked");
  }
  return parsed;
}

export type DnsResolverFn = typeof dns.lookup;

export function createPinnedLookup(customLookup: DnsResolverFn = dns.lookup) {
  return (
    hostname: string,
    options: dns.LookupOptions,
    callback: (err: NodeJS.ErrnoException | null, address: string | dns.LookupAddress[], family?: number) => void,
  ): void => {
    const cleanHost = stripBrackets(hostname).replace(/\.+$/, "");
    if (
      BLOCKED_HOSTNAMES.has(cleanHost) ||
      cleanHost.endsWith(".local") ||
      cleanHost.endsWith(".internal") ||
      cleanHost.endsWith(".localhost") ||
      cleanHost.endsWith(".arpa")
    ) {
      callback(new Error(`SSRF blocked hostname: ${hostname}`), "");
      return;
    }

    customLookup(cleanHost, { ...options, all: true }, (err, addresses) => {
      if (err) {
        callback(err, "");
        return;
      }
      const list = Array.isArray(addresses) ? addresses : [];
      const safe = list.filter((entry) => !isBlockedIpAddress(entry.address));
      if (list.length === 0 || safe.length !== list.length) {
        callback(new Error(`SSRF blocked private/reserved IP resolution for ${hostname}`), "");
        return;
      }
      if (options.all) {
        callback(null, safe);
      } else {
        callback(null, safe[0].address, safe[0].family);
      }
    });
  };
}

export interface SafeFetchResult {
  finalUrl: string;
  statusCode: number;
  contentType: string;
  latencyMs: number;
  html: string;
  tlsValid: boolean | null;
  tlsDaysRemaining: number | null;
}

export async function safeFetchHtml(
  rawUrl: string,
  opts: {
    maxBytes?: number;
    timeoutMs?: number;
    maxRedirects?: number;
    dnsLookup?: DnsResolverFn;
  } = {},
): Promise<SafeFetchResult> {
  const maxBytes = opts.maxBytes ?? 1_500_000;
  const timeoutMs = opts.timeoutMs ?? 6000;
  const maxRedirects = opts.maxRedirects ?? 3;
  const lookupHook = createPinnedLookup(opts.dnsLookup);

  let currentUrl = validatePublicTargetUrl(rawUrl);
  const start = Date.now();
  const wallDeadline = start + Math.max(timeoutMs * 2, timeoutMs + 3000);

  for (let hop = 0; hop <= maxRedirects; hop += 1) {
    const remainingWallMs = wallDeadline - Date.now();
    if (remainingWallMs <= 0) {
      throw new Error("Target inspection exceeded overall wall-clock timeout");
    }
    const hopTimeoutMs = Math.min(timeoutMs, remainingWallMs);
    const resp = await new Promise<{
      statusCode: number;
      headers: http.IncomingHttpHeaders;
      body: string;
      tlsValid: boolean | null;
      tlsDaysRemaining: number | null;
    }>((resolve, reject) => {
      const mod = currentUrl.protocol === "https:" ? https : http;
      let settled = false;
      const finish = (err?: Error, val?: {
        statusCode: number;
        headers: http.IncomingHttpHeaders;
        body: string;
        tlsValid: boolean | null;
        tlsDaysRemaining: number | null;
      }) => {
        if (settled) return;
        settled = true;
        clearTimeout(hardTimer);
        if (err) reject(err);
        else if (val) resolve(val);
      };
      const req = mod.request(
        {
          protocol: currentUrl.protocol,
          hostname: currentUrl.hostname,
          port: currentUrl.port || (currentUrl.protocol === "https:" ? 443 : 80),
          path: `${currentUrl.pathname}${currentUrl.search}`,
          method: "GET",
          lookup: lookupHook as unknown as typeof dns.lookup,
          timeout: hopTimeoutMs,
          headers: {
            "User-Agent": "FlowSentinel-Check/1.0 (+https://flowsentinel.io)",
            Accept: "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
          },
        },
        (res) => {
          const status = res.statusCode ?? 0;
          const headers = res.headers;

          let tlsValid: boolean | null = null;
          let tlsDaysRemaining: number | null = null;
          if (currentUrl.protocol === "https:") {
            const tlsSocket = res.socket as tls.TLSSocket | undefined;
            if (tlsSocket && typeof tlsSocket.getPeerCertificate === "function") {
              tlsValid = Boolean(tlsSocket.authorized);
              const cert = tlsSocket.getPeerCertificate();
              if (cert?.valid_to) {
                const exp = Date.parse(cert.valid_to);
                if (!Number.isNaN(exp)) {
                  tlsDaysRemaining = Math.round((exp - Date.now()) / 86_400_000);
                }
              }
            }
          }

          if (status >= 300 && status < 400 && headers.location) {
            res.destroy();
            finish(undefined, { statusCode: status, headers, body: "", tlsValid, tlsDaysRemaining });
            return;
          }

          const ct = String(headers["content-type"] || "").toLowerCase();
          if (ct && !ct.includes("text/html") && !ct.includes("application/xhtml") && !ct.includes("text/plain")) {
            res.destroy();
            finish(new Error(`Rejected non-HTML content-type before reading body: ${ct}`));
            return;
          }

          const chunks: Buffer[] = [];
          let total = 0;
          res.on("data", (chunk: Buffer) => {
            total += chunk.length;
            if (total > maxBytes) {
              res.destroy();
              finish(new Error("Response exceeded 1.5 MB byte limit"));
              return;
            }
            chunks.push(chunk);
          });
          res.on("end", () => {
            finish(undefined, {
              statusCode: status,
              headers,
              body: Buffer.concat(chunks).toString("utf8"),
              tlsValid,
              tlsDaysRemaining,
            });
          });
          res.on("error", (e) => finish(e));
        },
      );

      const hardTimer = setTimeout(() => {
        req.destroy();
        finish(new Error("Target request timed out"));
      }, hopTimeoutMs);

      req.on("timeout", () => {
        req.destroy();
        finish(new Error("Target request timed out"));
      });
      req.on("error", (e) => finish(e));
      req.end();
    });

    if (resp.statusCode >= 300 && resp.statusCode < 400 && resp.headers.location) {
      if (hop === maxRedirects) {
        throw new Error("Exceeded maximum redirects");
      }
      const nextRaw = new URL(String(resp.headers.location), currentUrl).toString();
      currentUrl = validatePublicTargetUrl(nextRaw);
      continue;
    }

    return {
      finalUrl: currentUrl.toString(),
      statusCode: resp.statusCode,
      contentType: String(resp.headers["content-type"] || ""),
      latencyMs: Date.now() - start,
      html: resp.body,
      tlsValid: resp.tlsValid,
      tlsDaysRemaining: resp.tlsDaysRemaining,
    };
  }

  throw new Error("Unreachable redirect loop termination");
}

export async function safePostJsonWebhook(
  rawUrl: string,
  payload: unknown,
  opts: { timeoutMs?: number; dnsLookup?: DnsResolverFn } = {},
): Promise<{ ok: boolean; statusCode: number }> {
  const targetUrl = validatePublicTargetUrl(rawUrl);
  const lookupHook = createPinnedLookup(opts.dnsLookup);
  const timeoutMs = opts.timeoutMs ?? 5000;
  const serialized = JSON.stringify(payload);

  return new Promise<{ ok: boolean; statusCode: number }>((resolve, reject) => {
    const mod = targetUrl.protocol === "https:" ? https : http;
    const req = mod.request(
      {
        protocol: targetUrl.protocol,
        hostname: stripBrackets(targetUrl.hostname),
        port: targetUrl.port || (targetUrl.protocol === "https:" ? 443 : 80),
        path: `${targetUrl.pathname}${targetUrl.search}`,
        method: "POST",
        lookup: lookupHook as unknown as typeof dns.lookup,
        timeout: timeoutMs,
        headers: {
          "User-Agent": "FlowSentinel-Alert/1.0 (+https://flowsentinel.io)",
          "Content-Type": "application/json",
          "Content-Length": Buffer.byteLength(serialized),
        },
      },
      (res) => {
        const statusCode = res.statusCode ?? 0;
        // Reject redirects strictly so webhook alert destinations cannot bounce into internal targets
        res.destroy();
        if (statusCode >= 300 && statusCode < 400) {
          reject(new Error("Webhook redirects are disallowed"));
          return;
        }
        resolve({ ok: statusCode >= 200 && statusCode < 300, statusCode });
      },
    );

    req.on("timeout", () => {
      req.destroy();
      reject(new Error("Webhook request timed out"));
    });
    req.on("error", (e) => reject(e));
    req.write(serialized);
    req.end();
  });
}
