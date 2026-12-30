import asyncio
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlparse

import httpx

from core.social_pool import normalize_platform
from database import get_connection, is_social_lead_suppressed, upsert_social_lead
from scrapers.social_bio_hunter import (
    hunt_linkedin_90d_active,
    hunt_social_bio_leads,
    hunt_x_recent_signals,
)


def extract_handle_from_url(platform: str, url: str) -> str:
    plat = normalize_platform(platform)
    raw = (url or "").strip().split("?")[0].rstrip("/")
    if not raw:
        return ""
    if raw.startswith("@"):
        return raw.lstrip("@").lower()
    try:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            return ""
        if plat == "linkedin":
            if len(parts) >= 2 and parts[0] in ("in", "company"):
                return f"{parts[0]}/{parts[1]}".lower()
            return parts[0].lower()
        if plat == "reddit":
            if len(parts) >= 2 and parts[0] in ("user", "u"):
                return parts[1].lower()
        return parts[0].lstrip("@").lower()
    except Exception:
        return ""


async def quick_site_pre_audit(website_url: str, timeout_s: float = 4.5) -> str:
    """Fetches public HTML (with SSRF guard & BloodBrowser JS rescue) and flags observable conversion markers."""
    from scrapers.crawl_engine import _is_safe_public_crawl_url

    url = (website_url or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return ""
    if not _is_safe_public_crawl_url(url):
        return ""

    raw_html = ""
    http_status = 0
    try:
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "FlowSentinel-PreCheck/1.0"})
            http_status = int(resp.status_code)
            if http_status == 200:
                raw_html = resp.text[:120_000]
    except Exception:
        pass

    html_low = raw_html.lower()
    needs_js_render = (not raw_html) or len(raw_html) < 400 or any(tok in html_low for tok in ('id="root"', "id='root'", 'id="app"', "id='app'", "__next", "enable javascript"))
    if needs_js_render:
        try:
            from core.blood_browser import blood_browser, find_blood_browser_binary
            if find_blood_browser_binary():
                bb_pages = await asyncio.wait_for(
                    blood_browser.batch_fetch_html([url], concurrency=1, timeout_ms=10000),
                    timeout=13.0,
                )
                if bb_pages and bb_pages[0]:
                    raw_html = bb_pages[0][:120_000]
                    http_status = 200
        except Exception:
            pass

    if not raw_html:
        return f"Site returned HTTP {http_status}" if http_status >= 400 else ""

    html_l = raw_html.lower()
    has_form = "<form" in html_l
    has_booking = any(k in html_l for k in ("calendly.com", "cal.com", "hubspot", "typeform"))
    has_checkout = any(k in html_l for k in ("stripe.com", "cdn.shopify.com", "/cart"))
    notes = []
    if not has_form and not has_booking and not has_checkout:
        notes.append("no direct form/booking embed seen on entry page")
    elif has_form:
        notes.append("lead capture form present on entry page")
    if "<meta name=\"viewport\"" not in html_l and "<meta name='viewport'" not in html_l:
        notes.append("missing mobile viewport tag")
    return "; ".join(notes)[:220]


async def hunt_reddit_intent_threads(keyword: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Discovers public Reddit threads where founders/operators ask pain questions (<30d)."""
    clean_q = quote_plus(f"{keyword} (broken OR alternative OR slow OR help OR recommendation)")
    url = f"https://www.reddit.com/search.json?q={clean_q}&sort=new&t=month&limit={min(25, max(5, limit * 2))}"
    results: List[Dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "OutboundOS-SocialRadar/1.0"}) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                return []
            children = (((resp.json() or {}).get("data") or {}).get("children") or [])
            for ch in children:
                post = ch.get("data") or {}
                author = (post.get("author") or "").strip()
                if not author or author in ("[deleted]", "AutoModerator"):
                    continue
                perma = (post.get("permalink") or "").strip()
                title = (post.get("title") or "").strip()
                sub = (post.get("subreddit_name_prefixed") or "").strip()
                if not title:
                    continue
                results.append({
                    "platform": "reddit",
                    "handle": author.lower(),
                    "profile_url": f"https://www.reddit.com/user/{author}",
                    "display_name": author,
                    "company_name": sub or author,
                    "recent_post_snippet": title[:220],
                    "recent_post_url": f"https://www.reddit.com{perma}" if perma else "",
                    "intent_signal": f"Active {sub} thread: {title[:150]}",
                    "lead_score": 82,
                })
                if len(results) >= limit:
                    break
    except Exception as exc:
        print(f"[SocialMassHunter] Reddit notice: {exc}")
    return results


def sync_verified_social_from_email_leads(limit: int = 250) -> Dict[str, int]:
    """
    Mirrors existing leads.social_profiles into independent social_leads cleanly
    while excluding any prospect who already replied, booked, or opted out via email.
    """
    conn = get_connection()
    synced = 0
    skipped = 0
    try:
        rows = conn.execute(
            """
            SELECT id, campaign_id, company_name, website, location, decision_maker,
                   social_profiles, COALESCE(site_signal, '') AS site_signal, lead_score, status
            FROM leads
            WHERE social_profiles IS NOT NULL
              AND social_profiles NOT IN ('', '{}')
              AND status IN ('discovered', 'ready_for_outreach', 'contacted', 'bounced')
            ORDER BY lead_score DESC, id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()

    for r in rows:
        d = dict(r)
        try:
            sp = json.loads(d["social_profiles"]) if isinstance(d["social_profiles"], str) else d["social_profiles"]
        except Exception:
            sp = {}
        if not isinstance(sp, dict):
            continue
        for raw_plat, url in sp.items():
            if raw_plat not in ("linkedin", "instagram", "twitter", "facebook"):
                continue
            plat = normalize_platform(raw_plat)
            clean_url = str(url or "").strip()
            if not clean_url:
                continue
            handle = extract_handle_from_url(plat, clean_url)
            if not handle:
                continue
            if is_social_lead_suppressed(profile_url=clean_url, handle=handle, platform=plat, linked_lead_id=d["id"]):
                skipped += 1
                continue
            upsert_social_lead({
                "campaign_id": d.get("campaign_id"),
                "linked_lead_id": d["id"],
                "platform": plat,
                "handle": handle,
                "profile_url": clean_url,
                "display_name": d.get("decision_maker") or d.get("company_name") or handle,
                "company_name": d.get("company_name") or handle,
                "website": d.get("website") or "",
                "location": d.get("location") or "United States",
                "intent_signal": d.get("site_signal") or f"Verified site social profile ({plat})",
                "lead_score": int(d.get("lead_score") or 65),
                "status": "discovered",
            })
            synced += 1

    return {"synced": synced, "skipped_suppressed": skipped}


async def hunt_social_mass_leads(
    keyword: str,
    location: str = "",
    platforms: Optional[List[str]] = None,
    limit: int = 30,
    campaign_id: Optional[int] = None,
    run_pre_audit: bool = True,
) -> Dict[str, Any]:
    """
    Social-first discovery agent (no email required) across X, Instagram, LinkedIn, Reddit, and Skool.
    """
    plats = {normalize_platform(p) for p in (platforms or ["twitter", "instagram", "linkedin", "reddit"])}
    tasks = []
    if "twitter" in plats:
        tasks.append(hunt_x_recent_signals(keyword, location, limit=max(8, limit // 2)))
    if "linkedin" in plats:
        tasks.append(hunt_linkedin_90d_active(keyword, location, limit=max(8, limit // 2)))
    if "reddit" in plats:
        tasks.append(hunt_reddit_intent_threads(keyword, limit=max(6, limit // 3)))
    if "instagram" in plats or "skool" in plats:
        tasks.append(hunt_social_bio_leads(keyword, location, limit=max(10, limit // 2), mode="general_b2b"))

    async def _hunt_blood_browser_social() -> List[Dict[str, Any]]:
        try:
            from core.blood_browser import blood_browser, find_blood_browser_binary
            if not find_blood_browser_binary():
                return []
            bb_res = await blood_browser.harvest_unlimited_leads(
                niche=keyword,
                location=location or "United States",
                target_count=max(6, min(20, limit)),
                concurrency=4,
                verify_mx=False,
                deep_contact_hop=True,
                save_to_campaign_id=None,
                sync_social=False,
            )
            mapped: List[Dict[str, Any]] = []
            for ld in bb_res.get("leads") or []:
                if not ld.get("socials"):
                    continue
                mapped.append({
                    "company_name": ld.get("company_name") or "",
                    "decision_maker": ld.get("decision_maker") or "",
                    "website": ld.get("website") or "",
                    "location": ld.get("location") or location or "United States",
                    "social_profiles": ld.get("socials") or {},
                    "intent_signal": ld.get("site_signal") or f"BloodBrowser live JS match: {keyword}",
                    "lead_score": int(ld.get("lead_score") or 78),
                })
            return mapped
        except Exception:
            return []

    tasks.append(_hunt_blood_browser_social())

    batches = await asyncio.gather(*tasks, return_exceptions=True)
    added = 0
    skipped = 0
    by_plat: Dict[str, int] = {}

    for batch in batches:
        if not isinstance(batch, list):
            continue
        for item in batch:
            sp_map = dict(item.get("social_profiles") or {})
            if item.get("platform") and item.get("profile_url"):
                sp_map[item["platform"]] = item["profile_url"]
            elif item.get("social_profile"):
                su = str(item["social_profile"]).lower()
                if "instagram.com" in su:
                    sp_map.setdefault("instagram", item["social_profile"])
                elif "linkedin.com" in su:
                    sp_map.setdefault("linkedin", item["social_profile"])
                elif "x.com" in su or "twitter.com" in su:
                    sp_map.setdefault("twitter", item["social_profile"])
                elif "skool.com" in su:
                    sp_map.setdefault("skool", item["social_profile"])

            for p_raw, p_url in sp_map.items():
                plat = normalize_platform(p_raw)
                if plat not in plats and "all" not in plats:
                    continue
                handle = (item.get("handle") or extract_handle_from_url(plat, p_url)).strip().lower()
                if not handle or not p_url:
                    continue
                if is_social_lead_suppressed(profile_url=p_url, handle=handle, platform=plat):
                    skipped += 1
                    continue

                site_url = str(item.get("website") or "").strip()
                pre_audit = ""
                if run_pre_audit and site_url.startswith("http") and not any(d in site_url.lower() for d in ("x.com", "twitter.com", "instagram.com", "linkedin.com", "reddit.com")):
                    pre_audit = await quick_site_pre_audit(site_url)

                upsert_social_lead({
                    "campaign_id": campaign_id,
                    "platform": plat,
                    "handle": handle,
                    "profile_url": p_url,
                    "display_name": item.get("decision_maker") or item.get("company_name") or handle,
                    "company_name": item.get("company_name") or handle,
                    "website": site_url,
                    "location": item.get("location") or location or "United States",
                    "bio_text": item.get("bio_snippet") or "",
                    "recent_post_snippet": item.get("recent_post_snippet") or item.get("intent_signal") or "",
                    "recent_post_url": item.get("recent_post_url") or "",
                    "pre_audit_summary": pre_audit,
                    "intent_signal": item.get("intent_signal") or "",
                    "lead_score": int(item.get("lead_score") or (85 if pre_audit or item.get("intent_signal") else 68)),
                    "status": "discovered",
                })
                added += 1
                by_plat[plat] = by_plat.get(plat, 0) + 1
                if added >= limit:
                    return {"added": added, "skipped": skipped, "by_platform": by_plat}

    return {"added": added, "skipped": skipped, "by_platform": by_plat}
