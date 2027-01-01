"""
BloodBrowserEngine (`core/blood_browser.py`)
-------------------------------------------
Integrates and upgrades `context-dot-dev/blood-browser` (fast JS-rendered
sub-30MB browser engine) into OutboundOS for:
1. Primary high-speed JS-capable website crawling (upgrading `crawl_website`).
2. Multi-wave, unlimited B2B lead discovery & parallel enrichment (`harvest_unlimited_leads`).
3. Structured page inspection (`markdown`, `text`, `extract --spec`, `tables`,
   `metadata`, JSON-LD, links, emails, phones, social profiles, screenshots).

Security guarantees:
- Strict public-URL SSRF guard (`_is_safe_public_crawl_url`) enforced before ANY URL
  is handed to `blood-browser`. Never passes `--allow-private-networks`.
- Every URL is normalized to `https://`/`http://` and validated against CLI flag
  injection (cannot begin with `-`, whitespace, or control chars).
- Respects bot/CAPTCHA gates (`CHALLENGE_PHRASES`): never attempts CAPTCHA bypass.
- Captures/screenshots stay inside `Path(settings.DATABASE_PATH).resolve().parent / "blood_captures"`
  with strict basename/path-traversal validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

from config import settings

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_BIN_CANDIDATES = (
    _PROJECT_ROOT / "repos" / "blood-browser" / "bin" / "blood-browser.exe",
    _PROJECT_ROOT / "repos" / "blood-browser" / "bin" / "blood-browser-windows-x64.exe",
    _PROJECT_ROOT / "repos" / "blood-browser" / "bin" / "blood-browser",
)

# Built-in extraction presets for `blood-browser extract --spec`
EXTRACTION_PRESETS: Dict[str, Dict[str, Any]] = {
    "contacts": {
        "title": "title",
        "h1": "h1",
        "mailto_links": {"selector": "a[href^='mailto:']", "all": True, "attr": "href"},
        "tel_links": {"selector": "a[href^='tel:']", "all": True, "attr": "href"},
        "social_links": {
            "selector": "a[href*='linkedin.com'], a[href*='instagram.com'], a[href*='twitter.com'], a[href*='x.com'], a[href*='facebook.com']",
            "all": True,
            "attr": "href",
        },
        "footer_text": "footer",
    },
    "pricing": {
        "title": "title",
        "headings": {"selector": "h1, h2, h3", "all": True},
        "prices": {"selector": "[class*='price'], [class*='plan'], [class*='tier']", "all": True},
        "ctas": {"selector": "a[href*='book'], a[href*='start'], a[href*='trial'], button", "all": True},
    },
    "directory": {
        "title": "title",
        "cards": {"selector": "article a[href], li a[href], .listing a[href], .card a[href]", "all": True, "attr": "href"},
        "card_titles": {"selector": "h2, h3, .company-name, .listing-title", "all": True},
    },
    "jobs": {
        "title": "title",
        "roles": {"selector": "h1, h2, h3, [class*='job'], [class*='role'], [class*='position']", "all": True},
        "apply_links": {"selector": "a[href*='apply'], a[href*='career'], a[href*='job']", "all": True, "attr": "href"},
    },
}

# Compact JS executed inside BloodBrowser's QuickJS/V8 realm per page in one shot
_LEAD_DOM_EXTRACT_JS = r"""(() => {
  const out = {
    mailto: [],
    tel: [],
    socials: {},
    json_ld: [],
    meta: {},
    contact_links: [],
    external_links: [],
    headings: []
  };
  const seenMail = new Set();
  const seenTel = new Set();
  const seenContact = new Set();
  const seenExt = new Set();
  const originHost = (location && location.hostname || '').toLowerCase().replace(/^www\./, '');

  for (const m of document.querySelectorAll('meta')) {
    const k = (m.getAttribute('name') || m.getAttribute('property') || '').toLowerCase();
    const v = (m.getAttribute('content') || '').trim();
    if (k && v && ['description','og:title','og:site_name','author','og:description'].includes(k)) {
      out.meta[k] = v.slice(0, 300);
    }
  }

  for (const h of document.querySelectorAll('h1, h2')) {
    const t = (h.textContent || '').replace(/\s+/g, ' ').trim();
    if (t && out.headings.length < 10) out.headings.push(t.slice(0, 140));
  }

  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      const parsed = JSON.parse(s.textContent || '{}');
      if (parsed && out.json_ld.length < 6) out.json_ld.push(parsed);
    } catch (_) {}
  }

  for (const a of document.querySelectorAll('a[href]')) {
    const raw = (a.getAttribute('href') || '').trim();
    const abs = (a.href || raw || '').trim();
    const low = abs.toLowerCase();
    if (!low || low.startsWith('javascript:') || low.startsWith('#')) continue;

    if (low.startsWith('mailto:')) {
      const em = low.slice(7).split('?')[0].trim();
      if (em && em.includes('@') && !seenMail.has(em) && seenMail.size < 25) {
        seenMail.add(em);
        out.mailto.push(em);
      }
      continue;
    }
    if (low.startsWith('tel:')) {
      const ph = abs.slice(4).split('?')[0].trim();
      if (ph && !seenTel.has(ph) && seenTel.size < 15) {
        seenTel.add(ph);
        out.tel.push(ph);
      }
      continue;
    }

    const text = (a.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    if (low.includes('linkedin.com/in/') || low.includes('linkedin.com/company/')) {
      if (!out.socials.linkedin) out.socials.linkedin = abs;
    } else if (low.includes('instagram.com/') && !low.includes('/p/') && !low.includes('/reel/')) {
      if (!out.socials.instagram) out.socials.instagram = abs;
    } else if ((low.includes('twitter.com/') || low.includes('x.com/')) && !low.includes('/status/')) {
      if (!out.socials.twitter) out.socials.twitter = abs;
    } else if (low.includes('facebook.com/') && !low.includes('/sharer')) {
      if (!out.socials.facebook) out.socials.facebook = abs;
    } else if (low.includes('youtube.com/')) {
      if (!out.socials.youtube) out.socials.youtube = abs;
    }

    try {
      const u = new URL(abs, location.href);
      const uHost = (u.hostname || '').toLowerCase().replace(/^www\./, '');
      const fullHref = u.href;
      if (originHost && (uHost === originHost || uHost.endsWith('.' + originHost))) {
        const pathAndText = (u.pathname + ' ' + text).toLowerCase();
        if (/(contact|about|team|founder|leadership|staff|quote|estimate|book|connect|reach)/.test(pathAndText)) {
          if (!seenContact.has(fullHref) && seenContact.size < 12) {
            seenContact.add(fullHref);
            out.contact_links.push(fullHref);
          }
        }
      } else if (u.protocol === 'http:' || u.protocol === 'https:') {
        if (!seenExt.has(fullHref) && seenExt.size < 25) {
          seenExt.add(fullHref);
          out.external_links.push({ href: fullHref, text });
        }
      }
    } catch (_) {}
  }

  return out;
})()"""

_SOCIAL_HANDLE_RE = {
    "linkedin": re.compile(r"https?://(?:www\.)?linkedin\.com/(in|company)/([A-Za-z0-9._%-]+)", re.I),
    "instagram": re.compile(r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]+)", re.I),
    "twitter": re.compile(r"https?://(?:www\.)?(?:twitter|x)\.com/([A-Za-z0-9_]+)", re.I),
    "facebook": re.compile(r"https?://(?:www\.)?facebook\.com/([A-Za-z0-9.]+)", re.I),
}

_EXCLUDED_SOCIAL_SLUGS = {
    "share", "sharer", "intent", "home", "explore", "login", "signup",
    "privacy", "terms", "help", "about", "company", "in", "p", "reel",
}

_FALLBACK_METRO_EXPANSIONS = [
    "Austin, TX",
    "Dallas, TX",
    "Houston, TX",
    "Atlanta, GA",
    "Phoenix, AZ",
    "Tampa, FL",
    "Orlando, FL",
    "Miami, FL",
    "Charlotte, NC",
    "Denver, CO",
    "Nashville, TN",
    "Columbus, OH",
    "Indianapolis, IN",
    "Chicago, IL",
    "Seattle, WA",
]

_MODIFIER_QUERY_PATTERNS = [
    '"{niche}" {loc} contact email',
    '{niche} {loc} official website',
    '{niche} in {loc} estimate OR quote',
    '{niche} near {loc} reviews',
    'top {niche} companies {loc}',
]

_DIRECTORY_HOST_HINTS = (
    "yelp.com", "angi.com", "homeadvisor.com", "thumbtack.com", "bbb.org",
    "yellowpages.com", "expertise.com", "houzz.com", "clutch.co", "upcity.com",
    "bark.com", "sortlist.com", "goodfirms.co", "g2.com", "capterra.com",
)


def _get_capture_root() -> Path:
    db_path = Path(settings.DATABASE_PATH).resolve()
    root = db_path.parent / "blood_captures"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_capture_file(filename: str) -> Path:
    clean = (filename or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or "\x00" in clean:
        raise ValueError("Invalid capture filename")
    if not re.match(r"^[A-Za-z0-9._-]+\.(?:png|jpg|jpeg|pdf)$", clean, re.I):
        raise ValueError("Unsupported capture extension")
    root = _get_capture_root().resolve()
    target = (root / clean).resolve()
    target.relative_to(root)  # raises ValueError on traversal
    if not target.is_file():
        raise FileNotFoundError(f"Capture not found: {clean}")
    return target


def normalize_public_url(raw_url: str) -> str:
    """Normalizes a target URL and strictly verifies it is a safe public HTTP(S) URL."""
    from scrapers.crawl_engine import _is_safe_public_crawl_url

    raw = (raw_url or "").strip()
    if not raw:
        raise ValueError("URL cannot be empty")
    if any(ch in raw for ch in ("\r", "\n", "\t", "\x00", " ")):
        raise ValueError("URL contains invalid whitespace or control characters")
    if raw.startswith("-"):
        raise ValueError("URL cannot start with CLI option prefix '-'")

    if not raw.lower().startswith(("http://", "https://")):
        if "://" in raw:
            raise ValueError(f"Unsupported URL scheme: {raw}")
        raw = "https://" + raw.lstrip("/")

    if not _is_safe_public_crawl_url(raw):
        raise ValueError(f"Blocked non-public or internal SSRF target URL: {raw}")
    return raw


def find_blood_browser_binary() -> Optional[Path]:
    env_bin = (os.getenv("BLOOD_BROWSER_BIN") or "").strip()
    if env_bin:
        p = Path(env_bin)
        if p.is_file():
            return p
    for cand in _DEFAULT_BIN_CANDIDATES:
        if cand.is_file():
            return cand
    found = shutil.which("blood-browser") or shutil.which("blood-browser.exe")
    if found:
        return Path(found)
    return None


def _subprocess_kwargs() -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def _extract_root_host(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower().strip(".")
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _parse_json_ld_contacts(json_ld_list: List[Any]) -> Dict[str, Any]:
    """Extracts structured company name, people/founders, emails, phones, and socials from JSON-LD."""
    info: Dict[str, Any] = {
        "company_name": "",
        "emails": [],
        "phones": [],
        "people": [],
        "socials": {},
    }
    if not isinstance(json_ld_list, list):
        return info

    def _walk(node: Any):
        if isinstance(node, list):
            for item in node:
                _walk(item)
            return
        if not isinstance(node, dict):
            return
        node_type = str(node.get("@type") or "").lower()
        name = str(node.get("name") or "").strip()
        if any(k in node_type for k in ("organization", "localbusiness", "corporation", "plumber", "contractor", "store", "medical", "professionalservice")):
            if name and not info["company_name"]:
                info["company_name"] = name[:90]
        if "person" in node_type and name and len(name.split()) >= 2:
            info["people"].append(name[:80])

        em = str(node.get("email") or "").replace("mailto:", "").strip().lower()
        if "@" in em and em not in info["emails"]:
            info["emails"].append(em)

        ph = str(node.get("telephone") or "").strip()
        if ph and ph not in info["phones"]:
            info["phones"].append(ph)

        same_as = node.get("sameAs")
        if isinstance(same_as, str):
            same_as = [same_as]
        if isinstance(same_as, list):
            for s in same_as:
                s_str = str(s or "").strip()
                low = s_str.lower()
                if "linkedin.com" in low and "linkedin" not in info["socials"]:
                    info["socials"]["linkedin"] = s_str
                elif "instagram.com" in low and "instagram" not in info["socials"]:
                    info["socials"]["instagram"] = s_str
                elif ("twitter.com" in low or "x.com" in low) and "twitter" not in info["socials"]:
                    info["socials"]["twitter"] = s_str
                elif "facebook.com" in low and "facebook" not in info["socials"]:
                    info["socials"]["facebook"] = s_str

        for key in ("founder", "employee", "employees", "contactPoint", "author", "publisher", "@graph"):
            if key in node:
                _walk(node[key])

    _walk(json_ld_list)
    return info


class BloodBrowserEngine:
    """Thread-safe wrapper and upgrade layer around the native `blood-browser` engine."""

    def __init__(self):
        self._doctor_cache: Optional[Dict[str, Any]] = None
        self._doctor_cache_ts: float = 0.0

    def get_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        now = time.time()
        if not force_refresh and self._doctor_cache and (now - self._doctor_cache_ts) < 60:
            return dict(self._doctor_cache)

        bin_path = find_blood_browser_binary()
        if not bin_path:
            res = {
                "installed": False,
                "ready": False,
                "binary_path": None,
                "version": None,
                "details": "blood-browser binary not found in repos/blood-browser/bin or PATH",
                "presets": sorted(EXTRACTION_PRESETS.keys()),
            }
            self._doctor_cache = res
            self._doctor_cache_ts = now
            return dict(res)

        try:
            proc = subprocess.run(
                [str(bin_path), "doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                **_subprocess_kwargs(),
            )
            out_txt = (proc.stdout or proc.stderr or "").strip()
            lines = [ln.strip() for ln in out_txt.splitlines() if ln.strip()]
            version = lines[0] if lines else "blood-browser"
            res = {
                "installed": True,
                "ready": proc.returncode == 0,
                "binary_path": str(bin_path),
                "version": version,
                "doctor_lines": lines,
                "exit_code": proc.returncode,
                "presets": sorted(EXTRACTION_PRESETS.keys()),
                "supported_commands": [
                    "render", "markdown", "html", "text", "links", "metadata",
                    "tables", "extract", "eval", "screenshot", "pdf", "harvest", "doctor",
                ],
                "mcp_server_script": str((_PROJECT_ROOT / "core" / "blood_browser_mcp.py")),
            }
        except Exception as exc:
            res = {
                "installed": True,
                "ready": False,
                "binary_path": str(bin_path),
                "version": None,
                "details": str(exc)[:220],
                "presets": sorted(EXTRACTION_PRESETS.keys()),
            }

        self._doctor_cache = res
        self._doctor_cache_ts = now
        return dict(res)

    def _run_cli_sync(
        self,
        args: List[str],
        timeout_seconds: int = 45,
    ) -> Tuple[int, str, str]:
        bin_path = find_blood_browser_binary()
        if not bin_path:
            raise RuntimeError("blood-browser binary not installed")
        proc = subprocess.run(
            [str(bin_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            **_subprocess_kwargs(),
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    async def batch_command(
        self,
        subcommand: str,
        urls: List[str],
        extra_args: Optional[List[str]] = None,
        concurrency: int = 6,
        timeout_ms: int = 22000,
        chunk_size: int = 12,
    ) -> List[Dict[str, Any]]:
        """Runs a BloodBrowser command across arbitrary URL counts in parallel chunks."""
        valid_urls: List[str] = []
        seen: Set[str] = set()
        results: List[Dict[str, Any]] = []

        for raw in urls or []:
            try:
                norm = normalize_public_url(raw)
            except ValueError as err:
                results.append({"url": raw, "status": 0, "error": str(err), "ok": False})
                continue
            if norm not in seen:
                seen.add(norm)
                valid_urls.append(norm)

        if not valid_urls:
            return results

        if not find_blood_browser_binary():
            for u in valid_urls:
                results.append({"url": u, "status": 0, "error": "blood-browser binary not installed", "ok": False})
            return results

        eff_conc = max(1, min(int(concurrency or 6), 32))
        eff_timeout_ms = max(3000, min(int(timeout_ms or 22000), 60000))
        eff_chunk = max(1, min(int(chunk_size or 12), 25))
        base_args = [
            subcommand,
            "--json",
            "--concurrency",
            str(eff_conc),
            "--timeout-ms",
            str(eff_timeout_ms),
        ]
        if extra_args:
            base_args.extend(extra_args)

        for start_idx in range(0, len(valid_urls), eff_chunk):
            batch = valid_urls[start_idx : start_idx + eff_chunk]
            proc_timeout = int((eff_timeout_ms / 1000.0) * max(2, (len(batch) + eff_conc - 1) // eff_conc) + 18)
            try:
                rc, stdout, stderr = await asyncio.to_thread(
                    self._run_cli_sync,
                    [*base_args, *batch],
                    proc_timeout,
                )
            except subprocess.TimeoutExpired:
                for u in batch:
                    results.append({"url": u, "status": 0, "error": "blood-browser batch timeout", "ok": False})
                continue
            except Exception as exc:
                for u in batch:
                    results.append({"url": u, "status": 0, "error": str(exc)[:200], "ok": False})
                continue

            parsed_batch: List[Dict[str, Any]] = []
            for line in (stdout or "").splitlines():
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                    status_val = int(obj.get("status") or 0)
                    has_payload = bool(obj.get("data") or obj.get("content"))
                    obj["ok"] = (not obj.get("error")) and (
                        (200 <= status_val < 400) or (status_val == 0 and has_payload)
                    )
                    parsed_batch.append(obj)
                except json.JSONDecodeError:
                    continue

            if parsed_batch:
                returned_urls = {p.get("url") for p in parsed_batch}
                results.extend(parsed_batch)
                # Ensure any missing URL from this chunk has a deterministic record
                for idx, u in enumerate(batch, start=1):
                    if u not in returned_urls and not any(str(p.get("request_id")) == str(idx) for p in parsed_batch):
                        results.append({"url": u, "status": 0, "error": (stderr or f"exit_code={rc}")[:200], "ok": False})
            else:
                err_msg = (stderr or stdout or f"blood-browser exit={rc}")[:220]
                for u in batch:
                    results.append({"url": u, "status": 0, "error": err_msg, "ok": False})

        return results

    async def batch_render_with_intel(
        self,
        urls: List[str],
        concurrency: int = 6,
        timeout_ms: int = 20000,
        outputs: str = "markdown,text,data",
        main_only: bool = False,
        selector: Optional[str] = None,
        extra_flags: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        args = ["--outputs", outputs, "--script", _LEAD_DOM_EXTRACT_JS]
        if main_only:
            args.append("--main-only")
        if selector and selector.strip():
            args.extend(["--selector", selector.strip()])
        if extra_flags:
            args.extend(extra_flags)
        return await self.batch_command(
            "render",
            urls,
            extra_args=args,
            concurrency=concurrency,
            timeout_ms=timeout_ms,
        )

    async def batch_fetch_html(
        self,
        urls: List[str],
        concurrency: int = 4,
        timeout_ms: int = 14000,
    ) -> List[str]:
        """Renders full JS DOM HTML across URLs via BloodBrowser without loading heavy media/fonts."""
        if not find_blood_browser_binary():
            return []
        recs = await self.batch_command(
            "html",
            urls,
            extra_args=["--block", "image", "--block", "media", "--block", "font"],
            concurrency=concurrency,
            timeout_ms=timeout_ms,
        )
        html_pages: List[str] = []
        for rec in recs:
            if not rec.get("ok"):
                continue
            raw_html = rec.get("content") or (rec.get("data") or {}).get("html") or ""
            if isinstance(raw_html, str) and raw_html.strip():
                html_pages.append(raw_html)
        return html_pages

    async def fetch_for_crawler(self, url: str, timeout_ms: int = 18000) -> Dict[str, Any]:
        """Single-URL high-speed JS fetch matching `scrapers/crawl_engine.crawl_website` schema."""
        t0 = time.time()
        try:
            norm = normalize_public_url(url)
        except ValueError as err:
            return {
                "success": False,
                "url": url,
                "load_seconds": round(time.time() - t0, 2),
                "markdown": "",
                "title": "",
                "description": "",
                "status_code": 0,
                "internal_links_count": 0,
                "external_links": [],
                "error": str(err),
                "engine": "blood-browser",
            }

        batch = await self.batch_render_with_intel(
            [norm],
            concurrency=1,
            timeout_ms=timeout_ms,
            outputs="markdown,text,data",
            extra_flags=["--timings", "--block", "image", "--block", "media", "--block", "font"],
        )
        elapsed = round(time.time() - t0, 2)
        if not batch or not batch[0].get("ok"):
            err = batch[0].get("error") if batch else "Empty blood-browser result"
            return {
                "success": False,
                "url": norm,
                "load_seconds": elapsed,
                "markdown": "",
                "title": (batch[0].get("title") if batch else "") or "",
                "description": "",
                "status_code": int((batch[0].get("status") if batch else 0) or 0),
                "internal_links_count": 0,
                "external_links": [],
                "error": str(err or "blood-browser render failed"),
                "engine": "blood-browser",
            }

        row = batch[0]
        payload = row.get("data") or {}
        if not isinstance(payload, dict):
            payload = {}
        dom_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        markdown = str(payload.get("markdown") or payload.get("text") or "").strip()
        if len(markdown) > 6000:
            markdown = markdown[:6000]
        meta = dom_data.get("meta") if isinstance(dom_data.get("meta"), dict) else {}
        raw_ext_links = dom_data.get("external_links") if isinstance(dom_data.get("external_links"), list) else []
        ext_links: List[str] = []
        for item in raw_ext_links:
            href = item.get("href") if isinstance(item, dict) else str(item)
            if href and href.startswith(("http://", "https://")) and href not in ext_links:
                ext_links.append(href)
        contact_links = dom_data.get("contact_links") if isinstance(dom_data.get("contact_links"), list) else []

        return {
            "success": bool(markdown),
            "url": str(row.get("url") or norm),
            "load_seconds": elapsed,
            "markdown": markdown,
            "title": str(row.get("title") or meta.get("og:title") or ""),
            "description": str(meta.get("description") or meta.get("og:description") or ""),
            "status_code": int(row.get("status") or 200),
            "internal_links_count": len(contact_links),
            "external_links": ext_links,
            "dom_intel": dom_data,
            "engine": "blood-browser",
        }

    async def capture_screenshot(
        self,
        url: str,
        full_page: bool = False,
        width: int = 1280,
        height: int = 720,
        dark: bool = False,
        fmt: str = "png",
        selector: Optional[str] = None,
        actions: Optional[List[Dict[str, Any]]] = None,
        wait_for: Optional[str] = None,
        delay_ms: Optional[int] = None,
        timeout_ms: int = 25000,
    ) -> Dict[str, Any]:
        norm = normalize_public_url(url)
        if not find_blood_browser_binary():
            raise RuntimeError("blood-browser binary not installed")

        safe_fmt = "jpeg" if (fmt or "").strip().lower() in ("jpg", "jpeg") else "png"
        ext = "jpg" if safe_fmt == "jpeg" else "png"
        safe_w = max(320, min(int(width or 1280), 2560))
        safe_h = max(320, min(int(height or 720), 2560))
        digest = hashlib.sha256(f"{norm}|{time.time()}".encode("utf-8")).hexdigest()[:10]
        filename = f"bb_{int(time.time())}_{digest}.{ext}"
        out_path = (_get_capture_root() / filename).resolve()

        args = [
            "screenshot",
            "-o",
            str(out_path),
            "--format",
            safe_fmt,
            "--viewport",
            f"{safe_w}x{safe_h}",
            "--timeout-ms",
            str(max(5000, min(int(timeout_ms or 25000), 60000))),
        ]
        if full_page:
            args.append("--full-page")
        if dark:
            args.append("--dark")
        args.extend(self._build_common_flags(
            selector=selector,
            actions=actions,
            wait_for=wait_for,
            delay_ms=delay_ms,
        ))
        args.append(norm)

        rc, stdout, stderr = await asyncio.to_thread(self._run_cli_sync, args, 45)
        if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            raise RuntimeError(f"Screenshot failed (exit={rc}): {(stderr or stdout)[:220]}")

        return {
            "success": True,
            "target_url": norm,
            "filename": filename,
            "format": safe_fmt,
            "media_url": f"/api/blood-browser/media/{filename}",
            "bytes": out_path.stat().st_size,
            "viewport": f"{safe_w}x{safe_h}",
            "full_page": bool(full_page),
        }

    @staticmethod
    def _normalize_actions(actions: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Validates and adapts ordered browser action steps (supports both `type+text` and `fill+value`)."""
        if not actions:
            return []
        if not isinstance(actions, list):
            raise ValueError("actions must be a JSON array")
        allowed_keys = {
            "click", "type", "text", "press", "select", "value", "hover",
            "scroll", "x", "y", "selector", "wait_for", "delay_ms", "evaluate", "check", "checked",
        }
        out: List[Dict[str, Any]] = []
        for idx, raw_step in enumerate(actions[:30]):
            if not isinstance(raw_step, dict):
                raise ValueError(f"Action #{idx} must be an object")
            if "fill" in raw_step:
                sel = str(raw_step.get("fill") or "").strip()
                val = str(raw_step.get("value") or "")
                if not sel:
                    raise ValueError(f"Action #{idx} fill selector missing")
                out.append({"evaluate": f"(() => {{ const el = document.querySelector({json.dumps(sel)}); if (el) el.value = ''; }})()"})
                if val:
                    out.append({"type": sel, "text": val})
                continue
            cleaned = {k: v for k, v in raw_step.items() if k in allowed_keys}
            if not cleaned:
                raise ValueError(f"Action #{idx} has no supported keys")
            out.append(cleaned)
        return out

    def _build_common_flags(
        self,
        *,
        selector: Optional[str] = None,
        main_only: bool = False,
        actions: Optional[List[Dict[str, Any]]] = None,
        spec: Optional[Dict[str, Any]] = None,
        script: Optional[str] = None,
        outputs: Optional[str] = None,
        wait_until: Optional[str] = None,
        wait_for: Optional[str] = None,
        wait_function: Optional[str] = None,
        delay_ms: Optional[int] = None,
        block: Optional[List[str]] = None,
        viewport: Optional[str] = None,
        dark: bool = False,
        no_javascript: bool = False,
        no_links: bool = False,
        no_images: bool = False,
        format_opt: Optional[str] = None,
        timings: bool = False,
        html_literal: Optional[str] = None,
    ) -> List[str]:
        flags: List[str] = []
        if selector and str(selector).strip():
            flags.extend(["--selector", str(selector).strip()])
        if main_only:
            flags.append("--main-only")
        norm_actions = self._normalize_actions(actions)
        if norm_actions:
            flags.extend(["--actions", json.dumps(norm_actions)])
        if isinstance(spec, dict) and spec:
            flags.extend(["--spec", json.dumps(spec)])
        if script and str(script).strip():
            flags.extend(["--script", str(script)])
        if outputs and str(outputs).strip():
            flags.extend(["--outputs", str(outputs).strip()])
        if wait_until and str(wait_until).strip() in ("settled", "load", "domcontentloaded", "networkidle0", "networkidle2"):
            flags.extend(["--wait-until", str(wait_until).strip()])
        if wait_for and str(wait_for).strip():
            flags.extend(["--wait-for", str(wait_for).strip()])
        if wait_function and str(wait_function).strip():
            flags.extend(["--wait-function", str(wait_function).strip()])
        if delay_ms is not None and int(delay_ms) > 0:
            flags.extend(["--delay-ms", str(min(30000, int(delay_ms)))])
        for b in (block or []):
            clean_b = str(b).strip().lower()
            if clean_b in ("image", "font", "style", "script", "media"):
                flags.extend(["--block", clean_b])
        if viewport and re.match(r"^\d{3,4}x\d{3,4}$", str(viewport).strip()):
            flags.extend(["--viewport", str(viewport).strip()])
        if dark:
            flags.append("--dark")
        if no_javascript:
            flags.append("--no-javascript")
        if no_links:
            flags.append("--no-links")
        if no_images:
            flags.append("--no-images")
        if format_opt and str(format_opt).strip().lower() in ("json", "csv", "png", "jpeg"):
            flags.extend(["--format", str(format_opt).strip().lower()])
        if timings:
            flags.append("--timings")
        if html_literal is not None:
            flags.extend(["--html", str(html_literal)])
        return flags

    async def run_capability(
        self,
        command: str,
        urls: Optional[List[str]] = None,
        *,
        html_literal: Optional[str] = None,
        preset: Optional[str] = None,
        spec: Optional[Dict[str, Any]] = None,
        script: Optional[str] = None,
        actions: Optional[List[Dict[str, Any]]] = None,
        outputs: Optional[str] = None,
        selector: Optional[str] = None,
        main_only: bool = False,
        wait_until: Optional[str] = None,
        wait_for: Optional[str] = None,
        wait_function: Optional[str] = None,
        delay_ms: Optional[int] = None,
        block: Optional[List[str]] = None,
        viewport: Optional[str] = None,
        dark: bool = False,
        no_javascript: bool = False,
        no_links: bool = False,
        no_images: bool = False,
        format_opt: Optional[str] = None,
        timings: bool = False,
        concurrency: int = 6,
        timeout_ms: int = 25000,
    ) -> Dict[str, Any]:
        """Executes any BloodBrowser page command (`render`, `markdown`, `html`, `text`, `links`, `metadata`, `tables`, `extract`, `eval`)."""
        cmd = (command or "").strip().lower()
        allowed_cmds = ("render", "markdown", "html", "text", "links", "metadata", "tables", "extract", "eval")
        if cmd not in allowed_cmds:
            raise ValueError(f"Unsupported BloodBrowser command: {command!r}")

        eff_spec = spec if (isinstance(spec, dict) and spec) else (
            EXTRACTION_PRESETS.get((preset or "").strip().lower()) if preset else None
        )
        if cmd == "extract" and not eff_spec:
            raise ValueError("extract command requires spec or preset")
        if cmd == "eval" and not (script and str(script).strip()):
            raise ValueError("eval command requires JavaScript script")
        if cmd == "render" and not outputs:
            outputs = "markdown,text,data" if script else "markdown,html,text"

        extra = self._build_common_flags(
            selector=selector,
            main_only=main_only,
            actions=actions,
            spec=eff_spec,
            script=script,
            outputs=outputs,
            wait_until=wait_until,
            wait_for=wait_for,
            wait_function=wait_function,
            delay_ms=delay_ms,
            block=block,
            viewport=viewport,
            dark=dark,
            no_javascript=no_javascript,
            no_links=no_links,
            no_images=no_images,
            format_opt=format_opt,
            timings=timings,
            html_literal=html_literal,
        )

        if html_literal is not None and not urls:
            if not find_blood_browser_binary():
                raise RuntimeError("blood-browser binary not installed")
            base_url = "https://example.org/"
            args = [cmd, "--json", "--timeout-ms", str(max(3000, min(int(timeout_ms or 25000), 60000))), *extra, base_url]
            rc, stdout, stderr = await asyncio.to_thread(self._run_cli_sync, args, 45)
            records = []
            for ln in (stdout or "").splitlines():
                ln = ln.strip()
                if ln.startswith("{"):
                    try:
                        obj = json.loads(ln)
                        obj["ok"] = not bool(obj.get("error"))
                        records.append(obj)
                    except json.JSONDecodeError:
                        continue
            if not records:
                raise RuntimeError((stderr or stdout or f"blood-browser exit={rc}")[:240])
            return {"success": bool(records[0].get("ok")), "command": cmd, "count": len(records), "results": records}

        target_urls = [u.strip() for u in (urls or []) if u and u.strip()]
        if not target_urls:
            raise ValueError("Provide at least one public URL or html_literal")
        records = await self.batch_command(
            cmd,
            target_urls,
            extra_args=extra,
            concurrency=concurrency,
            timeout_ms=timeout_ms,
        )
        return {
            "success": any(r.get("ok") for r in records),
            "command": cmd,
            "count": len(records),
            "results": records,
        }

    async def export_pdf(
        self,
        url: Optional[str] = None,
        *,
        html_literal: Optional[str] = None,
        paper: str = "letter",
        landscape: bool = False,
        print_background: bool = True,
        header_footer: bool = False,
        margin: Optional[str] = None,
        actions: Optional[List[Dict[str, Any]]] = None,
        viewport: Optional[str] = None,
        dark: bool = False,
        timeout_ms: int = 30000,
    ) -> Dict[str, Any]:
        """Prints a live public page (or literal HTML) to PDF cleanly inside blood_captures/."""
        if not find_blood_browser_binary():
            raise RuntimeError("blood-browser binary not installed")
        target = "https://example.org/"
        if html_literal is None:
            if not url:
                raise ValueError("Provide url or html_literal")
            target = normalize_public_url(url)

        safe_paper = str(paper or "letter").strip()
        if not re.match(r"^[A-Za-z0-9.]{1,20}$", safe_paper):
            safe_paper = "letter"
        digest = hashlib.sha256(f"{target}|{time.time()}".encode("utf-8")).hexdigest()[:10]
        filename = f"bb_{int(time.time())}_{digest}.pdf"
        out_path = (_get_capture_root() / filename).resolve()

        args = [
            "pdf",
            "-o",
            str(out_path),
            "--paper",
            safe_paper,
            "--timeout-ms",
            str(max(5000, min(int(timeout_ms or 30000), 60000))),
        ]
        if landscape:
            args.append("--landscape")
        if print_background:
            args.append("--print-background")
        if header_footer:
            args.append("--header-footer")
        if margin and re.match(r"^[A-Za-z0-9.\s]{1,30}$", str(margin).strip()):
            args.extend(["--margin", str(margin).strip()])
        args.extend(self._build_common_flags(
            actions=actions,
            viewport=viewport,
            dark=dark,
            html_literal=html_literal,
        ))
        args.append(target)

        rc, stdout, stderr = await asyncio.to_thread(self._run_cli_sync, args, 55)
        if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            raise RuntimeError(f"PDF export failed (exit={rc}): {(stderr or stdout)[:220]}")

        return {
            "success": True,
            "target_url": target if html_literal is None else "about:html",
            "filename": filename,
            "media_url": f"/api/blood-browser/media/{filename}",
            "bytes": out_path.stat().st_size,
            "paper": safe_paper,
            "landscape": bool(landscape),
        }

    def _extract_contacts_from_page_record(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        """Normalizes emails, phones, owner names, socials, and signals from one BloodBrowser record."""
        from core.human_browser import CHALLENGE_PHRASES
        from core.human_lead_finder import (
            EMAIL_REGEX,
            GENERIC_PREFIXES,
            _deobfuscate_emails,
            _filter_candidate_emails,
            extract_decision_maker_name,
        )
        from core.lead_replenisher import PHONE_REGEX, infer_owner_from_email

        url = str(rec.get("url") or "")
        root_host = _extract_root_host(url)
        payload = rec.get("data") or {}
        if not isinstance(payload, dict):
            payload = {}
        md = str(payload.get("markdown") or "")
        text = str(payload.get("text") or md)
        dom = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        combined_lower = (text[:4000] + "\n" + md[:4000]).lower()
        blocked = any(p in combined_lower for p in CHALLENGE_PHRASES)

        if blocked or not rec.get("ok"):
            return {
                "url": url,
                "host": root_host,
                "blocked": blocked,
                "ok": False,
                "emails": [],
                "phones": [],
                "socials": {},
                "contact_links": [],
                "external_links": [],
                "decision_maker": "",
                "company_name": "",
                "site_signal": "",
            }

        json_ld_info = _parse_json_ld_contacts(dom.get("json_ld") or [])
        deobf_text = _deobfuscate_emails(text + "\n" + md)
        raw_emails: Set[str] = set()
        for m in (dom.get("mailto") or []):
            if m:
                raw_emails.add(str(m).strip().lower())
        for m in json_ld_info["emails"]:
            if m:
                raw_emails.add(str(m).strip().lower())
        for m in EMAIL_REGEX.findall(deobf_text):
            raw_emails.add(m.strip().lower())
        filtered_emails = _filter_candidate_emails(raw_emails, root_host)

        # Preserve order: non-generic personal emails first, generic role emails second
        personal = [e for e in filtered_emails if e.split("@")[0] not in GENERIC_PREFIXES]
        generic = [e for e in filtered_emails if e.split("@")[0] in GENERIC_PREFIXES]
        ranked_emails = personal + generic

        phones: List[str] = []
        for p in [*(dom.get("tel") or []), *json_ld_info["phones"], *PHONE_REGEX.findall(text[:8000])]:
            clean_p = re.sub(r"\s+", " ", str(p or "").strip())
            if clean_p and sum(ch.isdigit() for ch in clean_p) >= 7 and clean_p not in phones:
                phones.append(clean_p[:28])

        socials: Dict[str, str] = {}
        for src in (dom.get("socials") or {}, json_ld_info["socials"]):
            if isinstance(src, dict):
                for k, v in src.items():
                    if k not in socials and v:
                        socials[k] = str(v)[:300]

        best_em_hint = ranked_emails[0] if ranked_emails else ""
        dm_name = ""
        if json_ld_info["people"]:
            dm_name = json_ld_info["people"][0]
        if not dm_name:
            dm_name = extract_decision_maker_name(md or text, best_em_hint)
        if not dm_name and best_em_hint:
            dm_name = infer_owner_from_email(best_em_hint)

        meta = dom.get("meta") if isinstance(dom.get("meta"), dict) else {}
        title_raw = str(rec.get("title") or meta.get("og:site_name") or "").strip()
        company = json_ld_info["company_name"] or ""
        if not company and title_raw:
            company = re.split(r"\s*[|\-–—:]\s*", title_raw)[0].strip()[:80]
        if not company and root_host:
            company = root_host.split(".")[0].replace("-", " ").title()

        headings = [str(h) for h in (dom.get("headings") or []) if h]
        signal = (meta.get("description") or (headings[0] if headings else "") or "")[:240]

        return {
            "url": url,
            "host": root_host,
            "blocked": False,
            "ok": True,
            "title": title_raw,
            "company_name": company or "Unknown",
            "decision_maker": dm_name or "Owner",
            "emails": ranked_emails,
            "phones": phones[:5],
            "socials": socials,
            "contact_links": list(dom.get("contact_links") or []),
            "external_links": list(dom.get("external_links") or []),
            "headings": headings,
            "markdown_preview": md[:2000],
            "site_signal": signal,
            "json_ld_count": len(dom.get("json_ld") or []),
        }

    async def inspect_url(
        self,
        url: str,
        preset: Optional[str] = None,
        spec: Optional[Dict[str, Any]] = None,
        selector: Optional[str] = None,
        main_only: bool = True,
        include_tables: bool = True,
        include_screenshot: bool = False,
        timeout_ms: int = 25000,
    ) -> Dict[str, Any]:
        """Deep structured BloodBrowser inspection + lead intelligence extraction for one URL."""
        norm = normalize_public_url(url)
        batch = await self.batch_render_with_intel(
            [norm],
            concurrency=1,
            timeout_ms=timeout_ms,
            outputs="markdown,text,data",
            main_only=main_only,
            selector=selector,
            extra_flags=["--timings"],
        )
        rec = batch[0] if batch else {"url": norm, "ok": False, "error": "No output"}
        intel = self._extract_contacts_from_page_record(rec)

        tables_data: Any = []
        if include_tables and rec.get("ok"):
            tbl_res = await self.batch_command("tables", [norm], extra_args=["--format", "json"], concurrency=1, timeout_ms=timeout_ms)
            if tbl_res and tbl_res[0].get("ok"):
                tables_data = tbl_res[0].get("data") or []

        eff_spec = spec if isinstance(spec, dict) and spec else EXTRACTION_PRESETS.get((preset or "").strip().lower())
        extracted_spec: Any = None
        if eff_spec and rec.get("ok"):
            spec_res = await self.batch_command(
                "extract",
                [norm],
                extra_args=["--spec", json.dumps(eff_spec)],
                concurrency=1,
                timeout_ms=timeout_ms,
            )
            if spec_res and spec_res[0].get("ok"):
                extracted_spec = spec_res[0].get("data")

        screenshot_info: Optional[Dict[str, Any]] = None
        if include_screenshot and rec.get("ok"):
            try:
                screenshot_info = await self.capture_screenshot(norm, timeout_ms=timeout_ms)
            except Exception as err:
                screenshot_info = {"success": False, "error": str(err)[:180]}

        return {
            "success": bool(rec.get("ok")),
            "url": str(rec.get("url") or norm),
            "status": int(rec.get("status") or 0),
            "error": rec.get("error"),
            "timings": rec.get("timings"),
            "intel": intel,
            "tables": tables_data,
            "extracted": extracted_spec,
            "screenshot": screenshot_info,
        }

    def _build_discovery_queries(self, niche: str, location: str, target_count: int) -> List[Tuple[str, str]]:
        """Generates diversified `(query, geo_label)` pairs so discovery scales past 10 results cleanly."""
        clean_niche = (niche or "").strip()
        clean_loc = (location or "United States").strip()
        if not clean_niche:
            return []

        pairs: List[Tuple[str, str]] = []
        seen_q: Set[str] = set()

        def _add(q: str, geo: str):
            q_norm = " ".join(q.split())
            if q_norm.lower() not in seen_q:
                seen_q.add(q_norm.lower())
                pairs.append((q_norm, geo))

        for pat in _MODIFIER_QUERY_PATTERNS:
            _add(pat.format(niche=clean_niche, loc=clean_loc), clean_loc)

        # If broad geo or high target volume requested, shard cleanly across major B2B hubs
        if target_count > 12 or clean_loc.lower() in {"united states", "us", "usa", "uk", "united kingdom", "canada", "all"}:
            max_metros = min(len(_FALLBACK_METRO_EXPANSIONS), max(3, (target_count // 12) + 2))
            for metro in _FALLBACK_METRO_EXPANSIONS[:max_metros]:
                _add(f"{clean_niche} {metro}", metro)
                if target_count >= 50:
                    _add(f'"{clean_niche}" {metro} contact email', metro)

        return pairs

    async def harvest_unlimited_leads(
        self,
        niche: str,
        location: str = "United States",
        target_count: int = 50,
        concurrency: int = 6,
        verify_mx: bool = True,
        deep_contact_hop: bool = True,
        save_to_campaign_id: Optional[int] = None,
        sync_social: bool = True,
        extra_seed_urls: Optional[List[str]] = None,
        strict_person_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Unlimited multi-wave B2B lead scraper powered by `blood-browser`:
        1. Diversified multi-source URL discovery (seed URLs + OpenStreetMap Overpass + DDG shards)
           plus directory outbound-link expansion.
        2. Parallel batch JS rendering (`blood-browser -j N`) capturing markdown, mailto, tel,
           JSON-LD, social URLs, and internal `/contact` links in one pass.
        3. Parallel Wave-2 `/contact` + `/about` hop for any site missing a direct email/owner.
        4. MX validation, buyer scoring, optional DB persistence into `leads` & `social_leads`.
        """
        from core.human_lead_finder import GENERIC_PREFIXES, verify_domain_mx
        from core.lead_replenisher import is_personal_owner_email
        from scrapers.lead_discovery import (
            ddg_search_clean,
            is_poisoned_url,
            sanitize_website_url,
            search_osm_leads,
            search_overpass_businesses,
        )

        t0 = time.time()
        cap = max(1, min(int(target_count or 50), 500))
        eff_conc = max(1, min(int(concurrency or 6), 24))
        is_global_location = any(
            tok in str(location or "").lower()
            for tok in ("uk", "london", "manchester", "toronto", "vancouver", "canada", "sydney", "melbourne", "australia", "dublin", "berlin", "singapore", "dubai", "global", "worldwide")
        )

        candidate_map: Dict[str, Dict[str, Any]] = {}  # root_host -> seed metadata
        directory_urls: List[str] = []

        def _register_candidate(raw_url: str, company_hint: str = "", source: str = "discovery", loc_hint: str = "", allow_global_flag: Optional[bool] = None):
            clean_u = sanitize_website_url(raw_url)
            use_global = is_global_location if allow_global_flag is None else bool(allow_global_flag)
            if not clean_u or is_poisoned_url(clean_u, allow_global=use_global):
                return
            try:
                norm_u = normalize_public_url(clean_u)
            except ValueError:
                return
            host = _extract_root_host(norm_u)
            if not host or any(d in host for d in _DIRECTORY_HOST_HINTS):
                if any(d in host for d in _DIRECTORY_HOST_HINTS) and norm_u not in directory_urls:
                    directory_urls.append(norm_u)
                return
            if host not in candidate_map:
                candidate_map[host] = {
                    "url": norm_u,
                    "host": host,
                    "company_hint": (company_hint or "").strip(),
                    "source": source,
                    "location": loc_hint or location,
                }

        # Step 1A: Explicit seed URLs / directory URLs supplied by user
        for seed in (extra_seed_urls or []):
            _register_candidate(seed, source="seed_url", loc_hint=location)

        # If any seed URL turned out to be a directory or aggregator, crawl it with BloodBrowser to harvest outbound company sites!
        if directory_urls:
            dir_recs = await self.batch_render_with_intel(directory_urls[:10], concurrency=min(eff_conc, 4), timeout_ms=22000)
            for rec in dir_recs:
                intel = self._extract_contacts_from_page_record(rec)
                for ext in intel.get("external_links") or []:
                    href = ext.get("href") if isinstance(ext, dict) else str(ext)
                    txt = ext.get("text") if isinstance(ext, dict) else ""
                    _register_candidate(href, company_hint=txt, source="directory_expansion", loc_hint=location)

        # Step 1B: OpenStreetMap Overpass API discovery (if a city/niche yields verified businesses)
        if niche.strip() or location.strip():
            try:
                overpass_rows = await search_overpass_businesses(
                    location,
                    limit=min(240, cap * 2),
                    niche=niche,
                    allow_global=is_global_location,
                )
                for r in overpass_rows or []:
                    _register_candidate(
                        r.get("website") or "",
                        company_hint=r.get("company_name") or "",
                        source="osm_overpass",
                        loc_hint=r.get("location") or location,
                        allow_global_flag=is_global_location,
                    )
            except Exception as exc:
                logger.warning(f"[BloodBrowser] Overpass discovery error: {exc}")
            try:
                osm_rows = await search_osm_leads(niche, location, limit=min(120, cap * 2), allow_global=is_global_location)
                for r in osm_rows or []:
                    _register_candidate(
                        r.get("website") or "",
                        company_hint=r.get("company_name") or "",
                        source="osm_nominatim",
                        loc_hint=r.get("location") or location,
                        allow_global_flag=is_global_location,
                    )
            except Exception as exc:
                logger.warning(f"[BloodBrowser] OSM discovery error: {exc}")

        # Step 1C: Sharded DDG query waves until target pool (~2.2x target_count) or queries exhausted
        queries = self._build_discovery_queries(niche, location, cap)
        pool_target = max(cap + 5, int(cap * 2.2))
        waves_executed = 0
        for q, geo_lbl in queries:
            if len(candidate_map) >= pool_target:
                break
            waves_executed += 1
            try:
                import inspect as _inspect
                is_global_geo = any(
                    tok in str(geo_lbl or location or "").lower()
                    for tok in ("uk", "london", "manchester", "toronto", "vancouver", "canada", "sydney", "melbourne", "australia", "dublin", "berlin", "singapore", "dubai", "global", "worldwide")
                )
                if _inspect.iscoroutinefunction(ddg_search_clean):
                    serp = await ddg_search_clean(q, max_results=min(20, max(10, cap)), allow_global=is_global_geo)
                else:
                    serp = await asyncio.to_thread(
                        ddg_search_clean,
                        q,
                        max_results=min(20, max(10, cap)),
                        allow_global=is_global_geo,
                    )
                    if _inspect.iscoroutine(serp):
                        serp = await serp
                for item in serp or []:
                    _register_candidate(
                        item.get("href") or item.get("url") or "",
                        company_hint=item.get("title") or "",
                        source="ddg_shard",
                        loc_hint=geo_lbl,
                        allow_global_flag=is_global_geo,
                    )
            except Exception as exc:
                logger.warning(f"[BloodBrowser] DDG shard failed ({q}): {exc}")

        target_hosts = list(candidate_map.keys())[:pool_target]
        wave1_urls = [candidate_map[h]["url"] for h in target_hosts]

        # Step 2: Parallel Wave 1 homepage extraction via BloodBrowser
        wave1_records = await self.batch_render_with_intel(
            wave1_urls,
            concurrency=eff_conc,
            timeout_ms=10000,
            extra_flags=["--block", "image", "--block", "media", "--block", "font"],
        )

        by_host: Dict[str, Dict[str, Any]] = {}
        wave2_hop_urls: List[str] = []
        seen_hop_urls: Set[str] = set()

        for rec in wave1_records:
            parsed = self._extract_contacts_from_page_record(rec)
            host = parsed.get("host") or _extract_root_host(rec.get("url") or "")
            if not host or parsed.get("blocked"):
                continue

            seed_meta = candidate_map.get(host, {})
            if seed_meta.get("company_hint") and (not parsed.get("company_name") or parsed["company_name"] == "Unknown"):
                parsed["company_name"] = re.split(r"\s*[|\-–—:]\s*", seed_meta["company_hint"])[0][:80]
            parsed["source"] = seed_meta.get("source", "blood-browser")
            parsed["location"] = seed_meta.get("location", location)
            by_host[host] = parsed

            # Queue Wave 2 contact/about hop if no personal email OR no emails at all
            has_personal = any(e.split("@")[0] not in GENERIC_PREFIXES for e in parsed.get("emails", []))
            if deep_contact_hop and parsed.get("ok") and (not parsed.get("emails") or not has_personal):
                hops = list(parsed.get("contact_links") or [])[:2]
                if not hops and parsed.get("url"):
                    hops = [urljoin(parsed["url"], "/contact")]
                for hu in hops:
                    try:
                        norm_hu = normalize_public_url(hu)
                    except ValueError:
                        continue
                    if norm_hu not in seen_hop_urls and norm_hu != parsed.get("url"):
                        seen_hop_urls.add(norm_hu)
                        wave2_hop_urls.append(norm_hu)

        # Step 3: Parallel Wave 2 `/contact` + `/about` hop in ONE batch
        if wave2_hop_urls:
            wave2_records = await self.batch_render_with_intel(
                wave2_hop_urls[: pool_target * 2],
                concurrency=eff_conc,
                timeout_ms=10000,
                extra_flags=["--block", "image", "--block", "media", "--block", "font"],
            )
            for rec in wave2_records:
                parsed2 = self._extract_contacts_from_page_record(rec)
                host = parsed2.get("host") or _extract_root_host(rec.get("url") or "")
                if host not in by_host or not parsed2.get("ok"):
                    continue
                cur = by_host[host]
                for em in parsed2.get("emails") or []:
                    if em not in cur["emails"]:
                        cur["emails"].append(em)
                for ph in parsed2.get("phones") or []:
                    if ph not in cur["phones"]:
                        cur["phones"].append(ph)
                for k, v in (parsed2.get("socials") or {}).items():
                    if k not in cur["socials"]:
                        cur["socials"][k] = v
                if cur["decision_maker"] in ("", "Owner") and parsed2.get("decision_maker") not in ("", "Owner"):
                    cur["decision_maker"] = parsed2["decision_maker"]

        # Step 4: Cached parallel MX / SMTP verification + quality ranking
        mx_cache: Dict[str, Tuple[bool, str]] = {}
        pre_candidates: List[Tuple[str, Dict[str, Any], str, List[str], str, Dict[str, str]]] = []
        skipped_no_contact = 0
        skipped_bad_mx = 0

        for host, item in by_host.items():
            emails = list(item.get("emails") or [])
            phones = item.get("phones") or []
            socials = item.get("socials") or {}

            # Keep personal emails ahead of role emails after Wave 2 merge
            dm_curr = item.get("decision_maker") or ""
            personal = [e for e in emails if is_personal_owner_email(e, decision_maker=dm_curr)]
            generic = [e for e in emails if e not in personal]
            emails = personal if strict_person_only else (personal + generic)
            best_email = emails[0] if emails else ""
            best_phone = phones[0] if phones else ""

            if strict_person_only and not best_email:
                skipped_no_contact += 1
                continue
            if not best_email and not best_phone and not socials:
                skipped_no_contact += 1
                continue
            pre_candidates.append((host, item, best_email, emails, best_phone, socials))

        if verify_mx and pre_candidates:
            unique_emails = sorted({c[2].lower() for c in pre_candidates if c[2]})
            mx_sem = asyncio.Semaphore(12)

            async def _check_mx(em_str: str):
                async with mx_sem:
                    try:
                        mx_res = await asyncio.to_thread(verify_domain_mx, em_str)
                        if isinstance(mx_res, dict):
                            return em_str, (bool(mx_res.get("valid", False)), str(mx_res.get("reason") or f"ok_mx:{mx_res.get('primary_mx', '')}"))
                        if isinstance(mx_res, tuple) and len(mx_res) >= 2:
                            return em_str, (bool(mx_res[0]), str(mx_res[1]))
                        return em_str, (bool(mx_res), "mx_checked")
                    except Exception as exc:
                        return em_str, (False, f"mx_error:{exc}")

            for em_k, mx_pair in await asyncio.gather(*[_check_mx(u) for u in unique_emails]):
                mx_cache[em_k] = mx_pair

        qualified_leads: List[Dict[str, Any]] = []
        for host, item, best_email, emails, best_phone, socials in pre_candidates:
            mx_ok = True
            mx_reason = "no_email_social_or_phone_only"
            if best_email and verify_mx:
                mx_ok, mx_reason = mx_cache.get(best_email.lower(), (False, "mx_unchecked"))
                if not mx_ok and not best_phone and not socials:
                    skipped_bad_mx += 1
                    continue
                if not mx_ok:
                    # Drop unverified email rather than bouncing later, keep phone/social lead
                    best_email = ""
                    emails = []
                if strict_person_only and not best_email:
                    skipped_bad_mx += 1
                    continue

            score = 35
            if best_email:
                is_pers = best_email.split("@")[0] not in GENERIC_PREFIXES
                score += 32 if is_pers else 18
                if mx_ok:
                    score += 12
            if best_phone:
                score += 10
            if item.get("decision_maker") not in ("", "Owner"):
                score += 8
            if socials:
                score += 5
            score = min(100, score)

            qualified_leads.append({
                "company_name": item.get("company_name") or host,
                "website": item.get("url"),
                "host": host,
                "email": best_email,
                "all_emails": emails[:6],
                "phone": best_phone,
                "decision_maker": item.get("decision_maker") or "Owner",
                "location": item.get("location") or location,
                "socials": socials,
                "mx_valid": bool(mx_ok and best_email),
                "mx_reason": mx_reason,
                "email_confidence": 82 if (best_email and mx_ok and best_email.split("@")[0] not in GENERIC_PREFIXES) else (68 if (best_email and mx_ok) else 0),
                "email_verification_status": "likely_valid" if (best_email and mx_ok) else "",
                "lead_score": score,
                "site_signal": item.get("site_signal") or "",
                "source": item.get("source") or "blood-browser",
            })

        qualified_leads.sort(key=lambda x: (x["lead_score"], bool(x["email"]), bool(x["phone"])), reverse=True)
        final_leads = qualified_leads[:cap]

        # Step 5: Persist into OutboundOS `leads` and `social_leads` if requested
        saved_lead_ids: List[int] = []
        saved_social_ids: List[int] = []
        resolved_campaign_id: Optional[int] = None

        if save_to_campaign_id is not None or sync_social:
            from database import resolve_campaign_id, save_lead, upsert_social_lead
            if save_to_campaign_id is not None:
                resolved_campaign_id = resolve_campaign_id(None if save_to_campaign_id <= 0 else save_to_campaign_id)
            elif sync_social:
                resolved_campaign_id = resolve_campaign_id(None)

            for ld in final_leads:
                linked_id: Optional[int] = None
                if save_to_campaign_id is not None and resolved_campaign_id is not None:
                    linked_id = save_lead(
                        resolved_campaign_id,
                        {
                            "company_name": ld["company_name"],
                            "website": ld["website"],
                            "email": ld["email"],
                            "phone": ld["phone"],
                            "location": ld["location"],
                            "social_profiles": ld["socials"],
                            "lead_score": ld["lead_score"],
                            "decision_maker": ld["decision_maker"],
                            "mx_valid": ld["mx_valid"],
                            "site_signal": ld["site_signal"],
                            "email_confidence": ld["email_confidence"],
                            "email_verification_status": ld["email_verification_status"],
                            "company_intel": json.dumps({"source": "blood-browser", "all_emails": ld["all_emails"]}),
                        },
                    )
                    saved_lead_ids.append(linked_id)

                if sync_social and ld["socials"]:
                    for plat_key, plat_url in ld["socials"].items():
                        rx = _SOCIAL_HANDLE_RE.get(plat_key)
                        if not rx:
                            continue
                        m = rx.search(plat_url)
                        if not m:
                            continue
                        handle = (m.group(2) if plat_key == "linkedin" else m.group(1)).strip("/").lower()
                        if not handle or handle in _EXCLUDED_SOCIAL_SLUGS or len(handle) < 2:
                            continue
                        db_plat = {"twitter": "twitter", "linkedin": "linkedin", "instagram": "instagram", "facebook": "facebook_page"}.get(plat_key)
                        if not db_plat:
                            continue
                        try:
                            sid = upsert_social_lead({
                                "campaign_id": resolved_campaign_id,
                                "linked_lead_id": linked_id,
                                "platform": db_plat,
                                "handle": handle,
                                "profile_url": plat_url,
                                "display_name": ld["decision_maker"],
                                "company_name": ld["company_name"],
                                "website": ld["website"],
                                "location": ld["location"],
                                "pre_audit_summary": ld["site_signal"],
                                "intent_signal": f"blood-browser:{niche}",
                                "lead_score": ld["lead_score"],
                            })
                            saved_social_ids.append(sid)
                        except Exception:
                            continue

        elapsed = round(time.time() - t0, 2)
        return {
            "success": True,
            "engine": "blood-browser",
            "niche": niche,
            "location": location,
            "requested_count": cap,
            "discovered_domains": len(candidate_map),
            "crawled_homepages": len(wave1_records),
            "crawled_contact_hops": len(wave2_hop_urls),
            "qualified_count": len(final_leads),
            "emails_found": sum(1 for l in final_leads if l["email"]),
            "phones_found": sum(1 for l in final_leads if l["phone"]),
            "social_profiles_found": sum(len(l["socials"]) for l in final_leads),
            "skipped_no_contact": skipped_no_contact,
            "skipped_bad_mx": skipped_bad_mx,
            "saved_lead_ids": saved_lead_ids,
            "saved_social_ids": saved_social_ids,
            "campaign_id": resolved_campaign_id,
            "waves_executed": waves_executed,
            "elapsed_seconds": elapsed,
            "leads": final_leads,
        }


blood_browser = BloodBrowserEngine()
