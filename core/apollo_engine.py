import asyncio
import html as _html
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from config import settings


class ApolloEngine:
    """
    Unified 'Own Apollo' Discovery & Decision-Maker Enrichment Engine:
    - Optional Native Apollo.io Integration: Uses APOLLO_API_KEY (/mixed_people/api_search & /people/match)
      whenever configured, plugging Apollo directly into OutboundOS campaigns.
    - Optional Hunter.io / AnymailFinder Enrichers: Uses HUNTER_API_KEY / ANYMAILFINDER_API_KEY when present.
    - Built-in $0 Enricher Waterfall: Uses batched headless Chromium (Playwright) to unlock 403/JS-only
      business websites + JSON-LD/about-page owner extraction + NominativeEnricher SMTP RCPT verification.
    """

    DEFAULT_TITLES = [
        "Owner",
        "Founder",
        "Co-Founder",
        "President",
        "CEO",
        "Managing Partner",
        "General Manager",
    ]

    @property
    def apollo_key(self) -> str:
        val = (getattr(settings, "APOLLO_API_KEY", "") or os.getenv("APOLLO_API_KEY", "")).strip()
        if not val:
            try:
                from database import get_system_state
                val = (get_system_state("apollo_api_key", "") or "").strip()
            except Exception:
                pass
        return val

    @property
    def hunter_key(self) -> str:
        val = (getattr(settings, "HUNTER_API_KEY", "") or os.getenv("HUNTER_API_KEY", "")).strip()
        if not val:
            try:
                from database import get_system_state
                val = (get_system_state("hunter_api_key", "") or "").strip()
            except Exception:
                pass
        return val

    @property
    def anymailfinder_key(self) -> str:
        return (getattr(settings, "ANYMAILFINDER_API_KEY", "") or os.getenv("ANYMAILFINDER_API_KEY", "")).strip()

    def get_capabilities(self) -> Dict[str, Any]:
        """Reports which enrichment layers are currently active without exposing secrets."""
        from core.nominative_enricher import is_port_25_blocked
        from scrapers.social_bio_hunter import get_social_platform_capabilities

        pw_ok = False
        try:
            import playwright.async_api  # noqa: F401
            pw_ok = True
        except Exception:
            pw_ok = False

        caps = {
            "built_in_free_apollo": True,
            "playwright_js_browser_extract": pw_ok,
            "apollo_api_configured": bool(self.apollo_key),
            "anymailfinder_configured": bool(self.anymailfinder_key),
            "hunter_configured": bool(self.hunter_key),
            "port_25_smtp_probing": "blocked_by_local_isp" if is_port_25_blocked() else "available_when_reachable",
        }
        caps.update(get_social_platform_capabilities())
        return caps

    async def search_apollo_leads(
        self,
        icp: str,
        location: str = "",
        titles: Optional[List[str]] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        Queries Apollo.io mixed_people/api_search when APOLLO_API_KEY is configured and
        returns structured candidates with decision-maker name, title, email, phone, and website.
        """
        key = self.apollo_key
        if not key:
            return []

        keywords = [w for w in re.split(r"[,;/|]+", (icp or "").strip()) if len(w.strip()) >= 3][:4]
        payload: Dict[str, Any] = {
            "person_titles": titles or self.DEFAULT_TITLES,
            "per_page": max(5, min(25, int(limit or 20))),
            "page": 1,
        }
        if keywords:
            payload["q_keywords"] = " ".join(keywords)
        clean_loc = (location or "").strip()
        if clean_loc and clean_loc.lower() not in ("global", "remote", "worldwide"):
            payload["person_locations"] = [clean_loc]

        headers = {
            "X-Api-Key": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        }
        people: List[Dict[str, Any]] = []
        try:
            async with httpx.AsyncClient(timeout=18.0) as client:
                resp = await client.post("https://api.apollo.io/api/v1/mixed_people/api_search", headers=headers, json=payload)
                if resp.status_code != 200:
                    print(f"[ApolloEngine] Apollo search HTTP {resp.status_code}: {resp.text[:160]}")
                    return []
                data = resp.json() or {}
                raw_people = data.get("people") or []
                for p in raw_people:
                    org = p.get("organization") or {}
                    dom = (org.get("primary_domain") or "").strip().lower().removeprefix("www.")
                    website = (org.get("website_url") or (f"https://{dom}" if dom else "")).strip()
                    full_name = (p.get("name") or f"{p.get('first_name', '')} {p.get('last_name', '')}").strip()
                    email = (p.get("email") or "").strip().lower()
                    # Only enrich person match if email isn't revealed in search response
                    if (not email or "not_unlocked" in email) and p.get("id"):
                        try:
                            m_resp = await client.post(
                                "https://api.apollo.io/api/v1/people/match",
                                headers=headers,
                                json={"id": p["id"], "reveal_personal_emails": False},
                            )
                            if m_resp.status_code == 200:
                                matched = (m_resp.json() or {}).get("person") or {}
                                email = (matched.get("email") or "").strip().lower()
                        except Exception:
                            pass
                    if not website and not email:
                        continue
                    phone_nums = org.get("phone") or (org.get("primary_phone") or {}).get("number") or ""
                    city_val = (p.get("city") or org.get("city") or "").strip()
                    state_val = (p.get("state") or org.get("state") or "").strip()
                    loc_str = ", ".join(x for x in (city_val, state_val) if x) or clean_loc or "United States"
                    title_role = (p.get("title") or "Owner").strip()
                    people.append({
                        "company_name": (org.get("name") or full_name or "").strip()[:45],
                        "website": website,
                        "domain": dom,
                        "email": email if ("@" in email and "not_unlocked" not in email) else "",
                        "decision_maker": full_name or "Owner",
                        "title": title_role,
                        "phone": str(phone_nums or "").strip(),
                        "location": loc_str,
                        "intent_signal": f"Apollo verified {title_role}" + (f" ({org.get('estimated_num_employees')} staff)" if org.get("estimated_num_employees") else ""),
                        "source": "apollo_api",
                    })
                    if len(people) >= limit:
                        break
        except Exception as exc:
            print(f"[ApolloEngine] Apollo search notice: {exc}")
        return people

    async def enrich_person_email(
        self,
        domain: str,
        full_name: str = "",
        company_name: str = "",
    ) -> Dict[str, Any]:
        """
        Resolves verified decision-maker email using configured Apollo/Hunter/Nominative/AnymailFinder APIs.
        Never fabricates unverified guesses.
        """
        dom = (domain or "").strip().lower().removeprefix("www.")
        name = (full_name or "").strip()
        if not dom or "." not in dom:
            return {"email": "", "decision_maker": name, "method": "invalid_domain"}

        parts = [p for p in name.split() if p]
        first = parts[0] if parts else ""
        last = parts[-1] if len(parts) >= 2 else ""

        # 1. Apollo People Match / Domain People Search if APOLLO_API_KEY configured
        if self.apollo_key:
            try:
                headers = {"X-Api-Key": self.apollo_key, "Content-Type": "application/json", "Accept": "application/json"}
                async with httpx.AsyncClient(timeout=12.0) as client:
                    if first and last:
                        resp = await client.post(
                            "https://api.apollo.io/api/v1/people/match",
                            headers=headers,
                            json={"first_name": first, "last_name": last, "domain": dom, "organization_name": company_name},
                        )
                        if resp.status_code == 200:
                            person = (resp.json() or {}).get("person") or {}
                            em = (person.get("email") or "").strip().lower()
                            if em and "@" in em and "not_unlocked" not in em:
                                return {
                                    "email": em,
                                    "decision_maker": (person.get("name") or name).strip(),
                                    "method": "apollo_match",
                                }
                    else:
                        resp = await client.post(
                            "https://api.apollo.io/api/v1/mixed_people/api_search",
                            headers=headers,
                            json={"q_organization_domains": dom, "person_titles": self.DEFAULT_TITLES, "per_page": 3},
                        )
                        if resp.status_code == 200:
                            for p in (resp.json() or {}).get("people") or []:
                                em = (p.get("email") or "").strip().lower()
                                if em and "@" in em and "not_unlocked" not in em:
                                    return {
                                        "email": em,
                                        "decision_maker": (p.get("name") or "").strip(),
                                        "method": "apollo_domain_search",
                                    }
            except Exception:
                pass

        # 2. Hunter.io Domain Search / Email Finder if HUNTER_API_KEY configured
        if self.hunter_key:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(
                        "https://api.hunter.io/v2/domain-search",
                        params={"domain": dom, "api_key": self.hunter_key, "limit": 5},
                    )
                    if resp.status_code == 200:
                        emails = ((resp.json() or {}).get("data") or {}).get("emails") or []
                        emails.sort(key=lambda e: (e.get("type") == "personal", int(e.get("confidence") or 0)), reverse=True)
                        for e in emails:
                            val = (e.get("value") or "").strip().lower()
                            if val and "@" in val and int(e.get("confidence") or 0) >= 70:
                                dm_found = " ".join(x for x in (e.get("first_name"), e.get("last_name")) if x).strip() or name
                                return {"email": val, "decision_maker": dm_found, "method": "hunter_api"}
            except Exception:
                pass

        # 3. Built-in Nominative Enricher (SMTP RCPT probe when Port 25 is open + AnymailFinder API fallback)
        if first:
            try:
                from core.nominative_enricher import find_decision_maker_email
                res = await find_decision_maker_email(first, last, dom, full_name=name)
                if res.get("email"):
                    return {"email": res["email"], "decision_maker": name, "method": res.get("method", "nominative")}
            except Exception:
                pass

        return {"email": "", "decision_maker": name, "method": "no_verified_email"}

    async def playwright_extract_contacts_batch(
        self,
        urls: List[str],
        *,
        require_water_icp: bool = True,
        allow_career_roles: bool = False,
        allow_global_tlds: bool = False,
        timeout_sec: float = 28.0,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Built-in headless Chromium extractor rescuing 403-blocked or JS-rendered websites
        (Wix, Squarespace, Cloudflare email-protection, React/SPA) in one shared browser session.
        Maps normalized URL -> {reachable, email, email_on_site, phone, decision_maker, text, company_name}.
        """
        clean_urls = [u for u in (urls or []) if isinstance(u, str) and u.startswith(("http://", "https://"))][:20]
        if not clean_urls:
            return {}

        try:
            from playwright.async_api import async_playwright
        except Exception:
            return {}

        from core.lead_replenisher import (
            EMAIL_REGEX,
            GENERIC_ROLE_PREFIXES,
            OWNER_TITLE_REGEX,
            PHONE_REGEX,
            _decode_cfemail,
            _extract_json_ld_details,
            is_clean_lead_email,
        )
        from core.clean_copywriter import _safe_first_name

        results: Dict[str, Dict[str, Any]] = {}
        sem = asyncio.Semaphore(5)

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(
                    headless=True,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
                context = await browser.new_context(
                    locale="en-US",
                    viewport={"width": 1280, "height": 800},
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                )

                # Block heavy static media/fonts so pages resolve in 1-2s cleanly
                async def _route_filter(route):
                    if route.request.resource_type in ("image", "media", "font"):
                        await route.abort()
                    else:
                        await route.continue_()

                await context.route("**/*", _route_filter)

                async def _inspect_url(base_url: str) -> None:
                    async with sem:
                        parsed = urlparse(base_url)
                        site_host = (parsed.netloc or "").lower().removeprefix("www.")
                        root_url = f"{parsed.scheme}://{parsed.netloc}"
                        rec: Dict[str, Any] = {
                            "reachable": False,
                            "email": "",
                            "email_on_site": False,
                            "phone": "",
                            "decision_maker": "",
                            "company_name": "",
                            "social_profiles": {},
                            "active_90d": False,
                            "recency_delta": 0,
                            "text": "",
                        }
                        page = None
                        try:
                            page = await context.new_page()
                            for target in (base_url, f"{root_url}/contact"):
                                try:
                                    resp = await page.goto(target, wait_until="domcontentloaded", timeout=7000)
                                    await page.wait_for_timeout(650)
                                    status_code = resp.status if resp else 200
                                    if status_code >= 400 and status_code not in (403,):
                                        continue
                                    html_src = await page.content()
                                    if not html_src or len(html_src) < 200:
                                        continue
                                    title_txt = (await page.title() or "").strip()
                                    body_txt = await page.evaluate("() => (document.body && document.body.innerText) ? document.body.innerText : ''")
                                    if any(blk in (title_txt + " " + body_txt[:400]).lower() for blk in ("just a moment", "attention required! | cloudflare", "access denied")):
                                        continue

                                    rec["reachable"] = True
                                    if len(rec["text"]) < 3500:
                                        rec["text"] = f"{rec['text']} {title_txt} {body_txt}".strip()[:4000]
                                    try:
                                        from scrapers.social_reach import detect_website_recency, extract_social_profiles_from_html
                                        sp = extract_social_profiles_from_html(html_src, base_url=root_url)
                                        for sk, sv in sp.items():
                                            if sv and not rec["social_profiles"].get(sk):
                                                rec["social_profiles"][sk] = sv
                                        r_sig = detect_website_recency(html_src, body_txt)
                                        rec["active_90d"] = rec["active_90d"] or bool(r_sig.get("active_90d"))
                                        if abs(int(r_sig.get("recency_score_delta") or 0)) > abs(int(rec.get("recency_delta") or 0)):
                                            rec["recency_delta"] = int(r_sig.get("recency_score_delta") or 0)
                                    except Exception:
                                        pass

                                    decoded = _html.unescape(html_src).replace("%40", "@")
                                    cf_ems = [_decode_cfemail(hx) for hx in re.findall(r'data-cfemail=["\']([0-9a-fA-F]{6,})["\']', decoded)]
                                    mailto_ems = re.findall(r'mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,12})', decoded, re.I)
                                    body_ems = EMAIL_REGEX.findall(f"{body_txt} {decoded[:20000]}")
                                    clean_ems = []
                                    for em in cf_ems + mailto_ems + body_ems:
                                        el = (em or "").lower().strip().rstrip(".,;:!?")
                                        if el and el not in clean_ems and is_clean_lead_email(
                                            el,
                                            website_domain=site_host,
                                            allow_career_roles=allow_career_roles,
                                            allow_global_tlds=allow_global_tlds,
                                        ):
                                            clean_ems.append(el)

                                    role_p = GENERIC_ROLE_PREFIXES + ("careers@", "jobs@", "hr@", "talent@", "hiring@")
                                    personal = next((e for e in clean_ems if not e.startswith(role_p)), "")
                                    chosen = personal or (clean_ems[0] if clean_ems else "")
                                    if chosen and (not rec["email"] or (rec["email"].startswith(role_p) and personal)):
                                        rec["email"] = chosen
                                        rec["email_on_site"] = True

                                    if not rec["phone"]:
                                        phs = PHONE_REGEX.findall(body_txt or decoded)
                                        if phs:
                                            rec["phone"] = phs[0]

                                    jld = _extract_json_ld_details(html_src)
                                    if jld.get("company_name") and not rec["company_name"]:
                                        rec["company_name"] = jld["company_name"]
                                    if jld.get("founder") and not rec["decision_maker"] and _safe_first_name(jld["founder"]):
                                        rec["decision_maker"] = jld["founder"]
                                    if not rec["decision_maker"]:
                                        m_dm = OWNER_TITLE_REGEX.search(body_txt or "")
                                        if m_dm:
                                            cand_dm = (m_dm.group(1) or m_dm.group(2) or m_dm.group(3) or "").strip()
                                            if _safe_first_name(cand_dm):
                                                rec["decision_maker"] = cand_dm

                                    # Stop crawling subpages once personal email & DM are both found
                                    if rec["email"] and not rec["email"].startswith(role_p) and rec["decision_maker"]:
                                        break
                                except Exception:
                                    continue
                        finally:
                            if page is not None:
                                try:
                                    await page.close()
                                except Exception:
                                    pass
                        results[base_url] = rec

                try:
                    await asyncio.wait_for(
                        asyncio.gather(*[_inspect_url(u) for u in clean_urls], return_exceptions=True),
                        timeout=timeout_sec,
                    )
                except asyncio.TimeoutError:
                    print("[ApolloEngine] Playwright contact extraction batch wrapped cleanly.")
                finally:
                    await context.close()
                    await browser.close()
        except Exception as exc:
            print(f"[ApolloEngine] Playwright browser notice: {exc}")

        return results


apollo_engine = ApolloEngine()
