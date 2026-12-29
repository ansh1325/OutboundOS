/* global document, window */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "playwright";

const PORT = 3199;
const BASE = `http://127.0.0.1:${PORT}`;
const SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR || "";

async function waitForReady(url, timeoutMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {
      // retry until up
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`Timed out waiting for server at ${url}`);
}

async function runViewportAudit(browser, viewport, routes, capturePrefix) {
  const ctx = await browser.newContext({ viewport });
  const page = await ctx.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  const serverErrors = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 500) serverErrors.push(`${res.status()} ${res.url()}`);
  });

  for (const route of routes) {
    await page.goto(`${BASE}${route}`, { waitUntil: "networkidle" });
    const overflow = await page.evaluate(() => ({
      scrollW: document.documentElement.scrollWidth,
      innerW: window.innerWidth,
    }));
    assert.ok(
      overflow.scrollW <= overflow.innerW + 2,
      `Horizontal overflow on ${route} (${viewport.width}x${viewport.height}): scrollWidth=${overflow.scrollW} > innerWidth=${overflow.innerW}`,
    );

    const axeRes = await new AxeBuilder({ page }).analyze();
    const badViolations = axeRes.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    assert.equal(
      badViolations.length,
      0,
      `Axe WCAG AA violations on ${route}: ${JSON.stringify(badViolations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length })))}`,
    );

    if (SCREENSHOT_DIR && route === "/") {
      fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `${capturePrefix}_home.png`),
        fullPage: false,
      });
    }
  }

  assert.deepEqual(consoleErrors, [], `Unexpected console errors: ${consoleErrors.join("; ")}`);

  // Interactive workbench SSRF block UI check & sample switcher
  if (viewport.width >= 1200) {
    await page.goto(`${BASE}/`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: "Shopify Storefront" }).click();
    await page.waitForSelector("text=Sample Roasters");

    await page.fill("#scanUrlInput", "http://127.0.0.1:3199/api/health");
    const [scanResp] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/api/scan")),
      page.getByRole("button", { name: "Check Conversion Flow" }).click(),
    ]);
    assert.equal(scanResp.status(), 400);
    await page.waitForSelector('#proof [role="alert"]');
    const alertText = await page.locator('#proof [role="alert"]').textContent();
    assert.match(alertText || "", /blocked|Private|Internal/i);

    // Clear consoleErrors before authenticated signup -> dashboard flow (ignoring expected 400 from SSRF test above)
    consoleErrors.length = 0;

    // Signup -> Dashboard -> clean render check
    await page.goto(`${BASE}/login?mode=signup`, { waitUntil: "networkidle" });
    const email = `e2e-${Date.now()}@example.com`;
    await page.fill("#authName", "E2E Auditor");
    await page.fill("#authWs", "E2E Test Studio");
    await page.fill("#authEmail", email);
    await page.fill("#authPass", "StrongTestPass!123");
    await page.getByRole("button", { name: /Create Workspace/i }).click();
    await page.waitForURL("**/dashboard");
    await page.waitForSelector("text=E2E Test Studio");

    const dashOverflow = await page.evaluate(() => ({
      scrollW: document.documentElement.scrollWidth,
      innerW: window.innerWidth,
    }));
    assert.ok(dashOverflow.scrollW <= dashOverflow.innerW + 2, "Dashboard horizontal overflow on desktop");
    const dashAxe = await new AxeBuilder({ page }).analyze();
    const dashBad = dashAxe.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    assert.equal(dashBad.length, 0, `Dashboard Axe violations: ${JSON.stringify(dashBad)}`);

    if (SCREENSHOT_DIR) {
      await page.screenshot({
        path: path.join(SCREENSHOT_DIR, `${capturePrefix}_dashboard.png`),
        fullPage: false,
      });
    }
    assert.deepEqual(consoleErrors, [], `Unexpected console errors on auth/dashboard: ${consoleErrors.join("; ")}`);
  }

  assert.deepEqual(pageErrors, [], `Unexpected uncaught page errors: ${pageErrors.join("; ")}`);
  assert.deepEqual(serverErrors, [], `Unexpected HTTP 5xx responses: ${serverErrors.join("; ")}`);
  await ctx.close();
}

async function main() {
  const nextBin = path.resolve("node_modules", "next", "dist", "bin", "next");
  const pgliteDir = fs.mkdtempSync(path.join(process.cwd(), ".pglite-e2e-"));
  const srv = spawn(process.execPath, [nextBin, "start", "-p", String(PORT), "-H", "127.0.0.1"], {
    shell: false,
    env: {
      ...process.env,
      NODE_ENV: "production",
      ALLOW_DEV_SECRET_FALLBACK: "1",
      ALLOW_PGLITE_IN_PROD: "1",
      AUTH_SECRET: "e2e-browser-auth-secret-32chars-minimum",
      PGLITE_DIR: pgliteDir,
      NEXT_PUBLIC_APP_URL: BASE,
      ALLOWED_APP_HOSTS: `127.0.0.1:${PORT},localhost:${PORT}`,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let srvLogs = "";
  srv.stderr.on("data", (d) => {
    srvLogs = (srvLogs + String(d)).slice(-1500);
  });

  try {
    try {
      await waitForReady(`${BASE}/api/health`, 35000);
    } catch (e) {
      throw new Error(`${e.message}\nServer stderr:\n${srvLogs}`);
    }

    // Verify response security headers on live production server
    const hdrResp = await fetch(`${BASE}/`);
    assert.equal(hdrResp.status, 200);
    assert.equal(hdrResp.headers.get("x-content-type-options"), "nosniff");
    assert.equal(hdrResp.headers.get("x-frame-options"), "DENY");
    assert.ok(hdrResp.headers.get("content-security-policy"), "CSP header missing");

    const browser = await chromium.launch({ headless: true });
    try {
      const routes = ["/", "/login", "/tools/contact-form-checker", "/integrations"];
      await runViewportAudit(browser, { width: 1440, height: 900 }, routes, "fs_desktop");
      await runViewportAudit(browser, { width: 390, height: 844 }, routes, "fs_mobile");
    } finally {
      await browser.close();
    }
    console.log("FLOWSENTINEL_E2E_OK: desktop(1440x900) + mobile(390x844) + axe-core WCAG AA + auth flow passed.");
  } finally {
    srv.kill();
    await new Promise((r) => setTimeout(r, 400));
    fs.rmSync(pgliteDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
