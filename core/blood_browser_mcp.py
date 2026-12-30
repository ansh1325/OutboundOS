"""
Zero-Dependency Universal MCP Stdio Server for BloodBrowser (`core/blood_browser_mcp.py`)
---------------------------------------------------------------------------------------
Exposes EVERY BloodBrowser capability (`doctor`, `render`, `markdown`, `extract`, `eval`,
`links`, `metadata`, `tables`, `screenshot`, `pdf`, `inspect`, and `harvest_unlimited_leads`)
over standard MCP stdio JSON-RPC 2.0 (supporting both newline-delimited and Content-Length framing)
natively on Windows, macOS, and Linux.

Usage in Antigravity / Claude Code / Cursor (`mcp_config.json`):
{
  "mcpServers": {
    "blood-browser": {
      "command": "D:\\radha can you buid it\\.venv\\Scripts\\python.exe",
      "args": ["D:\\radha can you buid it\\core\\blood_browser_mcp.py"]
    }
  }
}
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.blood_browser import EXTRACTION_PRESETS, blood_browser  # noqa: E402

SERVER_INFO = {"name": "blood-browser", "version": "0.1.12-outboundos"}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "bb_doctor",
        "description": "Check BloodBrowser binary path, version, trusted root certs, and all available commands/presets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "refresh": {"type": "boolean", "description": "Re-run `blood-browser doctor` instead of reading cache.", "default": False},
            },
        },
    },
    {
        "name": "bb_render",
        "description": "Render one or more URLs (or literal HTML) once and extract multiple outputs (`markdown,html,text,data`) with optional ordered `--actions` (`type`+`text`, `fill`+`value`, `click`, `select`, `scroll`, `wait_for`, `press`, `evaluate`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}, "description": "Public URLs to render in parallel."},
                "html": {"type": "string", "description": "Optional literal HTML instead of remote URLs."},
                "outputs": {"type": "string", "description": "Comma-separated: markdown,html,text,data,screenshot", "default": "markdown,html,text"},
                "actions": {"type": "array", "items": {"type": "object"}, "description": "Ordered browser actions run before extraction."},
                "script": {"type": "string", "description": "JavaScript expression to populate `data`."},
                "selector": {"type": "string"},
                "main_only": {"type": "boolean", "default": False},
                "wait_for": {"type": "string"},
                "wait_until": {"type": "string"},
                "delay_ms": {"type": "integer"},
                "viewport": {"type": "string", "description": "e.g. 1280x720"},
                "dark": {"type": "boolean", "default": False},
                "block": {"type": "array", "items": {"type": "string"}, "description": "Resources to block: image, font, style, script, media."},
                "no_javascript": {"type": "boolean", "default": False},
                "timings": {"type": "boolean", "default": False},
                "concurrency": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "bb_markdown",
        "description": "Fetch JS-rendered readable Markdown (single or parallel batch URLs, optional `--main-only` and `--actions`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "html": {"type": "string"},
                "main_only": {"type": "boolean", "default": True},
                "selector": {"type": "string"},
                "actions": {"type": "array", "items": {"type": "object"}},
                "no_links": {"type": "boolean", "default": False},
                "no_images": {"type": "boolean", "default": False},
                "concurrency": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "bb_extract",
        "description": f"Run CSS-selector + regex + attribute structured JSON extraction using a custom `spec` or preset ({', '.join(sorted(EXTRACTION_PRESETS.keys()))}), optionally after interactive `--actions`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "html": {"type": "string"},
                "spec": {"type": "object", "description": "Structured extraction spec JSON."},
                "preset": {"type": "string", "enum": sorted(EXTRACTION_PRESETS.keys())},
                "actions": {"type": "array", "items": {"type": "object"}},
                "selector": {"type": "string"},
                "concurrency": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "bb_eval",
        "description": "Execute JavaScript (`--script`) inside a live JS-rendered DOM (optionally after `--actions`) and return the JSON result.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "JavaScript code to evaluate."},
                "urls": {"type": "array", "items": {"type": "string"}},
                "html": {"type": "string"},
                "actions": {"type": "array", "items": {"type": "object"}},
                "concurrency": {"type": "integer", "default": 4},
            },
            "required": ["script"],
        },
    },
    {
        "name": "bb_links",
        "description": "Extract normalized internal and external links (`url`, `text`, `rel`, `internal`) across one or more URLs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "selector": {"type": "string"},
                "concurrency": {"type": "integer", "default": 6},
            },
            "required": ["urls"],
        },
    },
    {
        "name": "bb_metadata",
        "description": "Extract canonical URL, title, description, language, author, OpenGraph, Twitter Cards, feeds, icons, microdata, and JSON-LD.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "concurrency": {"type": "integer", "default": 6},
            },
            "required": ["urls"],
        },
    },
    {
        "name": "bb_tables",
        "description": "Extract HTML tables from one or more pages in clean JSON arrays or CSV format.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "html": {"type": "string"},
                "format": {"type": "string", "enum": ["json", "csv"], "default": "json"},
                "selector": {"type": "string"},
                "concurrency": {"type": "integer", "default": 6},
            },
        },
    },
    {
        "name": "bb_screenshot",
        "description": "Capture a viewport or full-page PNG/JPEG screenshot (with optional dark mode, CSS selector, and ordered actions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "full_page": {"type": "boolean", "default": False},
                "width": {"type": "integer", "default": 1280},
                "height": {"type": "integer", "default": 720},
                "dark": {"type": "boolean", "default": False},
                "format": {"type": "string", "enum": ["png", "jpeg"], "default": "png"},
                "selector": {"type": "string"},
                "actions": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["url"],
        },
    },
    {
        "name": "bb_pdf",
        "description": "Print a live web page or literal HTML report to PDF (paper size, landscape, backgrounds, header/footer, actions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "html": {"type": "string"},
                "paper": {"type": "string", "default": "letter"},
                "landscape": {"type": "boolean", "default": False},
                "print_background": {"type": "boolean", "default": True},
                "header_footer": {"type": "boolean", "default": False},
                "actions": {"type": "array", "items": {"type": "object"}},
                "dark": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "bb_inspect_lead_page",
        "description": "Full OutboundOS B2B lead intelligence inspection (emails, Cloudflare deobfuscation, phones, decision-maker, socials, JSON-LD, tables, presets, optional screenshot).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "preset": {"type": "string", "enum": sorted(EXTRACTION_PRESETS.keys())},
                "include_tables": {"type": "boolean", "default": True},
                "include_screenshot": {"type": "boolean", "default": False},
            },
            "required": ["url"],
        },
    },
    {
        "name": "bb_harvest_leads",
        "description": "Unlimited multi-wave B2B lead harvester combining geo-sharded DDG search, OpenStreetMap Overpass, directory outbound expansion, parallel JS rendering, Wave-2 /contact hops, MX verification, and optional DB persistence.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "niche": {"type": "string", "default": ""},
                "location": {"type": "string", "default": "United States"},
                "target_count": {"type": "integer", "default": 25},
                "concurrency": {"type": "integer", "default": 6},
                "verify_mx": {"type": "boolean", "default": True},
                "deep_contact_hop": {"type": "boolean", "default": True},
                "save_to_campaign_id": {"type": "integer"},
                "sync_social": {"type": "boolean", "default": False},
                "extra_seed_urls": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
]


async def _handle_tool_async(name: str, args: Dict[str, Any]) -> Any:
    if name == "bb_doctor":
        return blood_browser.get_status(force_refresh=bool(args.get("refresh", False)))
    if name == "bb_render":
        return await blood_browser.run_capability(
            "render",
            urls=args.get("urls"),
            html_literal=args.get("html"),
            outputs=args.get("outputs") or "markdown,html,text",
            actions=args.get("actions"),
            script=args.get("script"),
            selector=args.get("selector"),
            main_only=bool(args.get("main_only", False)),
            wait_for=args.get("wait_for"),
            wait_until=args.get("wait_until"),
            delay_ms=args.get("delay_ms"),
            viewport=args.get("viewport"),
            dark=bool(args.get("dark", False)),
            block=args.get("block"),
            no_javascript=bool(args.get("no_javascript", False)),
            timings=bool(args.get("timings", False)),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_markdown":
        return await blood_browser.run_capability(
            "markdown",
            urls=args.get("urls"),
            html_literal=args.get("html"),
            main_only=bool(args.get("main_only", True)),
            selector=args.get("selector"),
            actions=args.get("actions"),
            no_links=bool(args.get("no_links", False)),
            no_images=bool(args.get("no_images", False)),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_extract":
        return await blood_browser.run_capability(
            "extract",
            urls=args.get("urls"),
            html_literal=args.get("html"),
            spec=args.get("spec"),
            preset=args.get("preset"),
            actions=args.get("actions"),
            selector=args.get("selector"),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_eval":
        return await blood_browser.run_capability(
            "eval",
            urls=args.get("urls"),
            html_literal=args.get("html"),
            script=args.get("script"),
            actions=args.get("actions"),
            concurrency=int(args.get("concurrency") or 4),
        )
    if name == "bb_links":
        return await blood_browser.run_capability(
            "links",
            urls=args.get("urls"),
            selector=args.get("selector"),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_metadata":
        return await blood_browser.run_capability(
            "metadata",
            urls=args.get("urls"),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_tables":
        return await blood_browser.run_capability(
            "tables",
            urls=args.get("urls"),
            html_literal=args.get("html"),
            format_opt=args.get("format") or "json",
            selector=args.get("selector"),
            concurrency=int(args.get("concurrency") or 6),
        )
    if name == "bb_screenshot":
        return await blood_browser.capture_screenshot(
            url=str(args.get("url") or ""),
            full_page=bool(args.get("full_page", False)),
            width=int(args.get("width") or 1280),
            height=int(args.get("height") or 720),
            dark=bool(args.get("dark", False)),
            fmt=str(args.get("format") or "png"),
            selector=args.get("selector"),
            actions=args.get("actions"),
        )
    if name == "bb_pdf":
        return await blood_browser.export_pdf(
            url=args.get("url"),
            html_literal=args.get("html"),
            paper=str(args.get("paper") or "letter"),
            landscape=bool(args.get("landscape", False)),
            print_background=bool(args.get("print_background", True)),
            header_footer=bool(args.get("header_footer", False)),
            actions=args.get("actions"),
            dark=bool(args.get("dark", False)),
        )
    if name == "bb_inspect_lead_page":
        return await blood_browser.inspect_url(
            url=str(args.get("url") or ""),
            preset=args.get("preset"),
            include_tables=bool(args.get("include_tables", True)),
            include_screenshot=bool(args.get("include_screenshot", False)),
        )
    if name == "bb_harvest_leads":
        return await blood_browser.harvest_unlimited_leads(
            niche=str(args.get("niche") or ""),
            location=str(args.get("location") or "United States"),
            target_count=int(args.get("target_count") or 25),
            concurrency=int(args.get("concurrency") or 6),
            verify_mx=bool(args.get("verify_mx", True)),
            deep_contact_hop=bool(args.get("deep_contact_hop", True)),
            save_to_campaign_id=args.get("save_to_campaign_id"),
            sync_social=bool(args.get("sync_social", False)),
            extra_seed_urls=args.get("extra_seed_urls"),
        )
    raise ValueError(f"Unknown BloodBrowser MCP tool: {name}")


def _read_message() -> Tuple[Optional[Dict[str, Any]], str]:
    line = sys.stdin.buffer.readline()
    if not line:
        return None, "newline"
    decoded = line.decode("utf-8", errors="replace").strip()
    if not decoded:
        return _read_message()
    if decoded.lower().startswith("content-length:"):
        length = int(decoded.split(":", 1)[1].strip())
        while True:
            hdr = sys.stdin.buffer.readline()
            if not hdr or hdr in (b"\r\n", b"\n"):
                break
        payload = sys.stdin.buffer.read(length).decode("utf-8", errors="replace")
        return json.loads(payload), "framed"
    return json.loads(decoded), "newline"


def _write_message(msg: Dict[str, Any], framing: str) -> None:
    raw = json.dumps(msg, ensure_ascii=False)
    if framing == "framed":
        enc = raw.encode("utf-8")
        sys.stdout.buffer.write(f"Content-Length: {len(enc)}\r\n\r\n".encode("ascii") + enc)
    else:
        sys.stdout.buffer.write((raw + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def main() -> int:
    while True:
        try:
            req, framing = _read_message()
        except EOFError:
            break
        except Exception:
            continue
        if req is None:
            break

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if req_id is None and method.startswith("notifications/"):
            continue

        try:
            if method == "initialize":
                result: Dict[str, Any] = {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments") or {}
                out = asyncio.run(_handle_tool_async(tool_name, tool_args))
                result = {
                    "content": [{"type": "text", "text": json.dumps(out, indent=2, ensure_ascii=False)}],
                    "isError": False,
                }
            else:
                if req_id is not None:
                    _write_message(
                        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                        framing,
                    )
                continue

            if req_id is not None:
                _write_message({"jsonrpc": "2.0", "id": req_id, "result": result}, framing)
        except Exception as exc:
            if req_id is not None:
                if method == "tools/call":
                    _write_message(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
                        },
                        framing,
                    )
                else:
                    _write_message(
                        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}},
                        framing,
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
