---
name: blood-browser
description: Native ultra-fast (~29MB RAM) headless JS browser engine (`repos/blood-browser/bin/blood-browser.exe`, v0.1.12) wrapped by `core/blood_browser.py` and `core/blood_browser_mcp.py` for unlimited lead scraping, JS DOM extraction, ordered actions, screenshots, and PDFs.
---

# BloodBrowser Tool Usage Guide

Use `blood-browser` whenever you need fast JavaScript-rendered browsing, parallel multi-URL scraping, structured CSS/JSON-LD extraction, link/metadata graphs, table CSV/JSON extraction, ordered form/click workflows (`--actions`), screenshots, or PDF printing.

## 1. MCP Tools (Available via `blood-browser` MCP Server in Antigravity / Claude / Cursor)

- `bb_doctor` — Host/binary readiness check.
- `bb_harvest_leads` — Unlimited multi-wave B2B lead harvester (`niche`, `location`, `target_count`, optional `extra_seed_urls`, optional DB/social persistence).
- `bb_inspect_lead_page` — Full B2B lead intel (`emails`, Cloudflare deobfuscation, `phones`, `decision_maker`, `socials`, JSON-LD, `/contact` links, tables, presets, screenshot).
- `bb_render` — Single-load multi-output (`markdown,html,text,data`) with optional `--actions`, `--script`, `--selector`, `--wait-for`, `--block`, `--viewport`, `--dark`.
- `bb_markdown` — Parallel batch JS-rendered Markdown (`--main-only`, `--actions`).
- `bb_extract` — CSS/attribute/regex extraction via `--spec` JSON or presets (`contacts`, `pricing`, `directory`, `jobs`).
- `bb_eval` — Evaluate client-side JavaScript (`--script`) after optional `--actions`.
- `bb_links` / `bb_metadata` / `bb_tables` — Link graphs, OpenGraph/JSON-LD metadata, and JSON/CSV HTML tables.
- `bb_screenshot` / `bb_pdf` — Headless PNG/JPEG screenshots and PDF exports saved to `blood_captures/`.

## 2. Python API (`core.blood_browser.blood_browser`)

```python
from core.blood_browser import blood_browser

# Unlimited multi-wave scraping
res = await blood_browser.harvest_unlimited_leads("roofers", "Austin, TX", target_count=50, auto_save=True)

# Any CLI capability (render, markdown, html, text, links, metadata, tables, extract, eval)
out = await blood_browser.run_capability(
    "extract",
    urls=["https://example.com"],
    actions=[{"fill": "#q", "value": "plumbing"}, {"click": "button[type=submit]"}, {"wait_for": ".results"}],
    spec={"items": {"selector": ".card", "all": True, "fields": {"title": "h3", "url": {"selector": "a", "attr": "href"}}}},
)

# PDF export
pdf = await blood_browser.export_pdf("https://example.com", paper="A4", print_background=True)
```

## 3. HTTP Endpoints (`/api/blood-browser/*`)

- `GET /api/blood-browser/status`
- `POST /api/blood-browser/harvest`
- `POST /api/blood-browser/inspect`
- `POST /api/blood-browser/run`
- `POST /api/blood-browser/screenshot`
- `POST /api/blood-browser/pdf`
- `GET /api/blood-browser/media/{filename}`

## 4. Direct Windows CLI Rules

Always pass `--spec`, `--actions`, or `--script` via Python `subprocess.run([exe, ...])` or UTF-8 `@file.json` (never inline PowerShell single/double quotes, because PowerShell 5.1 strips embedded quotes). Never pass `--allow-private-networks`; all public URLs go through SSRF validation (`normalize_public_url`).
