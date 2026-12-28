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

export function isBlockedIpAddress(rawIp: string): boolean {
  const ip = (rawIp || "").trim().toLowerCase().split("%")[0];
  const ver = net.isIP(ip);
  if (ver === 0) return true;

  if (ver === 6) {
    if (ip === "::" || ip === "::1") return true;
    if (ip.startsWith("::ffff:")) {
      return isBlockedIpAddress(ip.slice(7));
    }
    if (ip.startsWith("fe80:") || ip.startsWith("fec0:")) return true; // link-local / site-local
    if (ip.startsWith("fc") || ip.startsWith("fd")) return true; // ULA fc00::/7
    if (ip.startsWith("ff")) return true; // multicast ff00::/8
    return false;
  }

  const val = ipv4ToInt(ip);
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

export function validatePublicTargetUrl(rawUrl: string): URL {
  let candidate = (rawUrl || "").trim();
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
  const host = parsed.hostname.toLowerCase();
  if (!host || BLOCKED_HOSTNAMES.has(host) || host.endsWith(".local") || host.endsWith(".internal") || host.endsWith(".localhost")) {
    throw new Error("Internal or local hostnames are blocked");
  }
  if (net.isIP(host) !== 0 && isBlockedIpAddress(host)) {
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
    const cleanHost = (hostname || "").toLowerCase();
    if (BLOCKED_HOSTNAMES.has(cleanHost) || cleanHost.endsWith(".local") || cleanHost.endsWith(".internal")) {
      callback(new Error(`SSRF blocked hostname: ${hostname}`), "");
      return;
    }

    customLookup(hostname, { ...options, all: true }, (err, addresses) => {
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

  for (let hop = 0; hop <= maxRedirects; hop += 1) {
    const resp = await new Promise<{
      statusCode: number;
      headers: http.IncomingHttpHeaders;
      body: string;
      tlsValid: boolean | null;
      tlsDaysRemaining: number | null;
    }>((resolve, reject) => {
      const mod = currentUrl.protocol === "https:" ? https : http;
      const req = mod.request(
        {
          protocol: currentUrl.protocol,
          hostname: currentUrl.hostname,
          port: currentUrl.port || (currentUrl.protocol === "https:" ? 443 : 80),
          path: `${currentUrl.pathname}${currentUrl.search}`,
          method: "GET",
          lookup: lookupHook as unknown as typeof dns.lookup,
          timeout: timeoutMs,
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
            resolve({ statusCode: status, headers, body: "", tlsValid, tlsDaysRemaining });
            return;
          }

          const ct = String(headers["content-type"] || "").toLowerCase();
          if (ct && !ct.includes("text/html") && !ct.includes("application/xhtml") && !ct.includes("text/plain")) {
            res.destroy();
            reject(new Error(`Rejected non-HTML content-type before reading body: ${ct}`));
            return;
          }

          const chunks: Buffer[] = [];
          let total = 0;
          res.on("data", (chunk: Buffer) => {
            total += chunk.length;
            if (total > maxBytes) {
              res.destroy();
              reject(new Error("Response exceeded 1.5 MB byte limit"));
              return;
            }
            chunks.push(chunk);
          });
          res.on("end", () => {
            resolve({
              statusCode: status,
              headers,
              body: Buffer.concat(chunks).toString("utf8"),
              tlsValid,
              tlsDaysRemaining,
            });
          });
          res.on("error", (e) => reject(e));
        },
      );

      req.on("timeout", () => {
        req.destroy();
        reject(new Error("Target request timed out"));
      });
      req.on("error", (e) => reject(e));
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
