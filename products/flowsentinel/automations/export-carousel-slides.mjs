import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

function resolveChromiumExecutable() {
  const localApp = process.env.LOCALAPPDATA || "";
  const pwRoot = path.join(localApp, "ms-playwright");
  if (fs.existsSync(pwRoot)) {
    const dirs = fs.readdirSync(pwRoot).filter((d) => d.startsWith("chromium-")).sort().reverse();
    for (const dir of dirs) {
      const p1 = path.join(pwRoot, dir, "chrome-win", "chrome.exe");
      if (fs.existsSync(p1)) return p1;
      const p2 = path.join(pwRoot, dir, "chrome-win64", "chrome.exe");
      if (fs.existsSync(p2)) return p2;
    }
  }
  return undefined;
}

const htmlPath = path.resolve("automations/creatives-and-reel-studio.html");
const outDir = path.resolve("marketing/creatives/slides");
fs.mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ headless: true, executablePath: resolveChromiumExecutable() });
const page = await browser.newPage({ viewport: { width: 1200, height: 1500 } });
await page.goto(pathToFileURL(htmlPath).href, { waitUntil: "networkidle" });

const slides = page.locator("section.slide");
const count = await slides.count();
for (let i = 0; i < count; i += 1) {
  const outFile = path.join(outDir, `slide-${i + 1}.png`);
  await slides.nth(i).screenshot({ path: outFile });
  console.log(`Exported ${outFile}`);
}
await browser.close();
