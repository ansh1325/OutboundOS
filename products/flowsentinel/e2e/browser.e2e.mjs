/* global AbortSignal, document, window */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "playwright";

async function pickFreePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.unref();
    s.on("error", reject);
    s.listen(0, "127.0.0.1", () => {
      const addr = s.address();
      const port = addr && typeof addr === "object" ? addr.port : 3299;
      s.close(() => resolve(port));
    });
  });
}

let PORT = 3199;
let BASE = `http://127.0.0.1:${PORT}`;
const SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR || "";

async function waitForServerReady(srv, healthUrl, timeoutMs = 60000) {
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Timed out waiting for Next.js Ready banner")), timeoutMs);
    const onData = (chunk) => {
      if (chunk.toString().includes("Ready in")) {
        clearTimeout(timer);
        srv.stdout.off("data", onData);
        resolve();
      }
    };
    srv.stdout.on("data", onData);
    srv.once("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Next.js server exited prematurely with code ${code}`));
    });
  });
  const res = await fetch(healthUrl, { signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) {
    throw new Error(`Health check failed with status ${res.status}`);
  }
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
    await page.goto(`${BASE}${route}`, { waitUntil: "domcontentloaded", timeout: 30000 });
    await page.waitForLoadState("load", { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(300);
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
    await page.goto(`${BASE}/`, { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForSelector("text=Shopify Storefront", { timeout: 20000 });
    await page.getByRole("button", { name: "Shopify Storefront" }).click();
    await page.waitForSelector("text=Sample Roasters");

    await page.fill("#scanUrlInput", `${BASE}/api/health`);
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

    // Signup -> Dashboard -> clean render check + full monitor/alert/report CRUD flow
    await page.goto(`${BASE}/login?mode=signup&plan=starter`, { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForSelector("#authName", { timeout: 20000 });
    const email = `e2e-${Date.now()}@example.com`;
    await page.fill("#authName", "E2E Auditor");
    await page.fill("#authWs", "E2E Test Studio");
    await page.fill("#authEmail", email);
    await page.fill("#authPass", "StrongTestPass!123");
    await page.getByRole("button", { name: /Create Workspace/i }).click();
    await page.waitForURL("**/dashboard**", { timeout: 25000 });
    await page.waitForSelector("text=E2E Test Studio", { timeout: 20000 });

    // Add Alert Channel -> Verify listed -> Remove Alert Channel
    await page.selectOption("#alType", "email");
    await page.fill("#alDest", "ops@e2estudio.example");
    await page.getByRole("button", { name: /Save Alert Channel/i }).click();
    await page.waitForSelector("text=ops@e2estudio.example", { timeout: 15000 });
    const alertRemoveBtn = page.locator("form button:has-text('Remove')").first();
    await alertRemoveBtn.click();
    await page.waitForSelector("text=Alert channel removed.", { timeout: 15000 });

    // Add Monitor -> Toggle Pause/Resume -> View Check History -> Navigate Public Status Report
    await page.fill("#monName", "Primary Checkout");
    await page.fill("#monUrl", "https://example.com");
    await page.getByRole("button", { name: /Add Monitor/i }).click();
    await page.waitForSelector("text=Primary Checkout", { timeout: 25000 });
    await page.getByRole("button", { name: "Check History" }).first().click();
    await page.waitForSelector("text=Recent Automated & On-Demand Runs", { timeout: 15000 });
    await page.getByRole("button", { name: "Pause" }).first().click();
    await page.waitForSelector("text=Paused", { timeout: 15000 });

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
    await page.getByRole("link", { name: /Public Report/i }).first().click();
    await page.waitForURL("**/report/**", { timeout: 20000 });
    await page.waitForSelector("text=Primary Checkout", { timeout: 15000 });
    const repAxe = await new AxeBuilder({ page }).analyze();
    const repBad = repAxe.violations.filter((v) => v.impact === "critical" || v.impact === "serious");
    assert.equal(repBad.length, 0, `Public Report Axe violations: ${JSON.stringify(repBad)}`);
    assert.deepEqual(consoleErrors, [], `Unexpected console errors on auth/dashboard/report: ${consoleErrors.join("; ")}`);
  }

  assert.deepEqual(pageErrors, [], `Unexpected uncaught page errors: ${pageErrors.join("; ")}`);
  assert.deepEqual(serverErrors, [], `Unexpected HTTP 5xx responses: ${serverErrors.join("; ")}`);
  await Promise.race([ctx.close().catch(() => {}), new Promise((r) => setTimeout(r, 4000))]);
}

async function main() {
  PORT = await pickFreePort();
  BASE = `http://127.0.0.1:${PORT}`;
  const nextBin = path.resolve("node_modules", "next", "dist", "bin", "next");
  const srv = spawn(process.execPath, [nextBin, "start", "-p", String(PORT), "-H", "127.0.0.1"], {
    shell: false,
    env: {
      ...process.env,
      NODE_ENV: "production",
      ALLOW_DEV_SECRET_FALLBACK: "1",
      ALLOW_PGLITE_IN_PROD: "1",
      PGLITE_MEMORY: "1",
      AUTH_SECRET: "e2e-browser-auth-secret-32chars-minimum",
      NEXT_PUBLIC_APP_URL: BASE,
      ALLOWED_APP_HOSTS: `127.0.0.1:${PORT},localhost:${PORT}`,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let srvLogs = "";
  srv.stdout.resume();
  srv.stderr.on("data", (d) => {
    srvLogs = (srvLogs + String(d)).slice(-1500);
  });

  try {
    try {
      await waitForServerReady(srv, `${BASE}/api/health`, 60000);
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
      await Promise.race([browser.close().catch(() => {}), new Promise((r) => setTimeout(r, 8000))]);
    }
    console.log("FLOWSENTINEL_E2E_OK: desktop(1440x900) + mobile(390x844) + axe-core WCAG AA + auth flow passed.");
  } finally {
    srv.kill("SIGKILL");
    await new Promise((r) => setTimeout(r, 300));
  }
  process.exit(0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
