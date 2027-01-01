import asyncio
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urlparse

import httpx

from config import settings
from scrapers.lead_discovery import ddg_search_clean, is_poisoned_url

EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
URL_RE = re.compile(r"https?://[^\s)\"'>]+", re.IGNORECASE)
SOCIAL_ROOTS = ("instagram.com", "x.com", "twitter.com", "tiktok.com", "skool.com", "facebook.com", "linkedin.com", "github.com")
_STALE_YEAR_RE = re.compile(r"\b(201[89]|202[0-3])\b")


def _cfg_secret(attr: str, state_key: str) -> str:
    val = (getattr(settings, attr, "") or os.getenv(attr, "")).strip()
    if not val:
        try:
            from database import get_system_state
            val = (get_system_state(state_key, "") or "").strip()
        except Exception:
            pass
    return val


def _extract_email_and_site(combined_text: str) -> tuple[str, str]:
    emails = [e.lower().rstrip(".,;:!?") for e in EMAIL_RE.findall(combined_text or "")]
    ext_urls = [
        u.rstrip(".,;:!?")
        for u in URL_RE.findall(combined_text or "")
        if not any(s in u.lower() for s in SOCIAL_ROOTS)
    ]
    return (emails[0] if emails else ""), (ext_urls[0] if ext_urls else "")


def _is_within_days(iso_ts: str, days: int = 90) -> bool:
    if not iso_ts:
        return True
    try:
        dt = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) <= timedelta(days=days)
    except Exception:
        return True


def get_social_platform_capabilities() -> Dict[str, Any]:
    """Reports active 30-90d live social & platform lead channels without exposing secrets."""
    return {
        "linkedin_x_website_extractor": True,
        "website_90d_recency_scoring": True,
        "google_news_90d_catalysts": True,
        "github_90d_founders": True,
        "hackernews_90d_builders": True,
        "serper_90d_linkedin_x": bool(_cfg_secret("SERPER_API_KEY", "serper_api_key")),
        "x_official_api_v2": bool(_cfg_secret("X_BEARER_TOKEN", "x_bearer_token")),
        "apify_social_actors": bool(_cfg_secret("APIFY_API_TOKEN", "apify_api_token")),
        "linkedin_session_connected": bool(_cfg_secret("LINKEDIN_LI_AT", "linkedin_li_at")),
    }


async def _serper_90d_search(query: str, num: int = 10) -> List[Dict[str, Any]]:
    """Queries Google via Serper strictly filtered to the past 90 days (tbs=qdr:m3)."""
    key = _cfg_secret("SERPER_API_KEY", "serper_api_key")
    if not key:
        return []
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={"X-API-Key": key, "Content-Type": "application/json"},
                json={"q": query, "gl": "us", "hl": "en", "tbs": "qdr:m3", "num": min(20, max(5, num))},
            )
            if resp.status_code == 200:
                return (resp.json() or {}).get("organic") or []
    except Exception as exc:
        print(f"[SocialSignal] Serper notice: {exc}")
    return []


async def hunt_linkedin_90d_active(
    keyword: str,
    location: str = "",
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    Hunts LinkedIn decision-makers verified active within the last 30-90 days
    (avoiding stale bulk database dumps per 2026 live-activity sourcing).
    """
    clean_kw = (keyword or "founder").strip()
    clean_loc = (location or "").strip()
    results: List[Dict[str, Any]] = []
    seen = set()

    # 1. Serper qdr:m3 strictly targets LinkedIn posts/activity from the past 90 days
    if _cfg_secret("SERPER_API_KEY", "serper_api_key"):
        queries = [
            f'site:linkedin.com/posts "{clean_kw}" {clean_loc} ("hiring" OR "founder" OR "owner" OR "looking for")'.strip(),
            f'site:linkedin.com/in "{clean_kw}" {clean_loc} ("founder" OR "owner" OR "CEO")'.strip(),
        ]
        batches = await asyncio.gather(*[_serper_90d_search(q, num=limit) for q in queries], return_exceptions=True)
        for batch in batches:
            if not isinstance(batch, list):
                continue
            for item in batch:
                link = (item.get("link") or "").strip()
                title = (item.get("title") or "").strip()
                snippet = (item.get("snippet") or "").strip()
                date_str = (item.get("date") or "").strip()
                if not link or "linkedin.com" not in link.lower():
                    continue
                if _STALE_YEAR_RE.search(f"{date_str} {snippet[:60]}"):
                    continue
                em, ext_site = _extract_email_and_site(f"{title} {snippet}")
                person_name = re.split(r"\s*(?:\||—|–|-|:|on LinkedIn)\s*", title)[0].strip()[:40]
                dedup = link.split("?")[0].lower()
                if dedup in seen or len(person_name) < 3:
                    continue
                seen.add(dedup)
                results.append({
                    "company_name": person_name,
                    "decision_maker": person_name,
                    "email": em,
                    "website": ext_site or link,
                    "social_profile": link,
                    "social_profiles": {"linkedin": link.split("?")[0]},
                    "bio_snippet": snippet[:180],
                    "intent_signal": f"Active on LinkedIn (<90d{' · ' + date_str if date_str else ''}): {snippet[:130]}",
                    "active_90d": True,
                    "source": "linkedin_90d",
                })
                if len(results) >= limit:
                    return results

    # 2. User-provided authenticated LinkedIn Voyager session (optional)
    li_at = _cfg_secret("LINKEDIN_LI_AT", "linkedin_li_at")
    if li_at and len(results) < limit:
        try:
            q_enc = quote_plus(f"{clean_kw} {clean_loc}".strip())
            url = f"https://www.linkedin.com/voyager/api/search/dash/clusters?q=all&query=(keywords:{q_enc},flagshipSearchIntent:SEARCH_SRP,queryParameters:(resultType:List(CONTENT)))"
            headers = {
                "csrf-token": "ajax:0",
                "cookie": f"li_at={li_at}; JSESSIONID=\"ajax:0\";",
                "x-restli-protocol-version": "2.0.0",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36",
            }
            async with httpx.AsyncClient(timeout=10.0, headers=headers) as client:
                r = await client.get(url)
                if r.status_code == 200:
                    txt = r.text
                    for m in re.finditer(r'"publicIdentifier"\s*:\s*"([^"]+)"', txt):
                        pid = m.group(1).strip()
                        p_url = f"https://www.linkedin.com/in/{pid}"
                        if p_url in seen:
                            continue
                        seen.add(p_url)
                        results.append({
                            "company_name": pid.replace("-", " ").title()[:40],
                            "decision_maker": pid.replace("-", " ").title()[:40],
                            "email": "",
                            "website": p_url,
                            "social_profile": p_url,
                            "social_profiles": {"linkedin": p_url},
                            "bio_snippet": f"Active LinkedIn content creator matching {clean_kw}",
                            "intent_signal": f"Active LinkedIn creator (<90d): {clean_kw}",
                            "active_90d": True,
                            "source": "linkedin_90d",
                        })
                        if len(results) >= limit:
                            break
        except Exception as exc:
            print(f"[SocialSignal] LinkedIn session notice: {exc}")

    return results[:limit]


async def hunt_x_recent_signals(
    keyword: str,
    location: str = "",
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    Hunts X/Twitter founders & operators posting within the last 7-90 days,
    extracting expanded bio websites, emails, and active X handles.
    """
    clean_kw = (keyword or "founder").strip()
    clean_loc = (location or "").strip()
    results: List[Dict[str, Any]] = []
    seen = set()

    # 1. Official X API v2 recent search (strictly active within last 7 days)
    x_tok = _cfg_secret("X_BEARER_TOKEN", "x_bearer_token")
    if x_tok:
        try:
            q_str = f'({clean_kw}) (founder OR owner OR hiring OR building) -is:retweet lang:en'
            if clean_loc and clean_loc.lower() not in ("global", "remote", "united states", "us"):
                q_str += f' "{clean_loc.split(",")[0].strip()}"'
            params = {
                "query": q_str[:480],
                "max_results": max(10, min(25, limit * 2)),
                "tweet.fields": "created_at,author_id",
                "expansions": "author_id",
                "user.fields": "name,username,description,url,location",
            }
            async with httpx.AsyncClient(timeout=12.0, headers={"Authorization": f"Bearer {x_tok}"}) as client:
                r = await client.get("https://api.twitter.com/2/tweets/search/recent", params=params)
                if r.status_code == 200:
                    payload = r.json() or {}
                    users = {u["id"]: u for u in ((payload.get("includes") or {}).get("users") or []) if u.get("id")}
                    for tw in payload.get("data") or []:
                        u = users.get(tw.get("author_id") or "", {})
                        uname = (u.get("username") or "").strip()
                        if not uname or uname.lower() in seen:
                            continue
                        seen.add(uname.lower())
                        bio = (u.get("description") or "").strip()
                        em, ext_site = _extract_email_and_site(f"{bio} {tw.get('text', '')}")
                        site_url = ext_site or (u.get("url") or "").strip()
                        x_url = f"https://x.com/{uname}"
                        results.append({
                            "company_name": (u.get("name") or uname).strip()[:45],
                            "decision_maker": (u.get("name") or uname).strip()[:45],
                            "email": em,
                            "website": site_url or x_url,
                            "social_profile": x_url,
                            "social_profiles": {"twitter": x_url},
                            "location": (u.get("location") or clean_loc or "").strip(),
                            "bio_snippet": bio[:180],
                            "intent_signal": f"Active on X ({tw.get('created_at', '')[:10]}): {(tw.get('text') or '')[:120]}",
                            "active_90d": True,
                            "source": "x_recent",
                        })
                        if len(results) >= limit:
                            return results
        except Exception as exc:
            print(f"[SocialSignal] X v2 notice: {exc}")

    # 2. Serper qdr:m3 site:x.com search (strictly <= 90 days)
    if _cfg_secret("SERPER_API_KEY", "serper_api_key") and len(results) < limit:
        rows = await _serper_90d_search(f'site:x.com "{clean_kw}" {clean_loc} ("founder" OR "owner" OR "hiring")'.strip(), num=limit)
        for item in rows:
            link = (item.get("link") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("snippet") or "").strip()
            if "x.com/" not in link.lower() and "twitter.com/" not in link.lower():
                continue
            em, ext_site = _extract_email_and_site(f"{title} {snippet}")
            if not em and not ext_site:
                continue
            dedup = em or urlparse(ext_site).netloc.lower()
            if not dedup or dedup in seen:
                continue
            seen.add(dedup)
            cname = re.split(r"\s*(?:\(|•|\||—|–|-|:)\s*", title)[0].strip()[:45] or dedup
            results.append({
                "company_name": cname,
                "decision_maker": cname,
                "email": em,
                "website": ext_site or link,
                "social_profile": link,
                "social_profiles": {"twitter": link.split("?")[0]},
                "bio_snippet": snippet[:180],
                "intent_signal": f"Active on X (<90d): {snippet[:120]}",
                "active_90d": True,
                "source": "x_recent",
            })
            if len(results) >= limit:
                break

    return results[:limit]


async def hunt_live_builder_and_news_signals(
    keyword: str,
    location: str = "",
    limit: int = 8,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    $0 built-in live 30-90d recency feeds requiring ZERO API keys:
    - GitHub 90-day active founders/builders (with blog URL, email, and twitter_username)
    - Hacker News Algolia 90-day launches/Show HN/Who's hiring
    - Google News when:90d active local/industry business catalysts
    """
    clean_kw = re.sub(r"[^a-zA-Z0-9\s\-]", " ", (keyword or "business")).strip()[:45] or "business"
    results: List[Dict[str, Any]] = []
    seen_hosts = set()
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    cutoff_90d_epoch = now_epoch - (90 * 86400)

    async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "OutboundOS-LiveSignals/1.0"}, follow_redirects=True) as client:
        # A. Hacker News & GitHub active builders (SaaS, B2B, engineering/job_search modes)
        if mode in ("job_search", "general_b2b", "auto"):
            try:
                hn_q = quote_plus(f"{clean_kw} Show HN OR launch" if mode != "job_search" else f"{clean_kw} hiring")
                rhn = await client.get(
                    f"https://hn.algolia.com/api/v1/search_by_date?query={hn_q}&tags=story&numericFilters=created_at_i>{cutoff_90d_epoch}&hitsPerPage={min(12, limit)}"
                )
                if rhn.status_code == 200:
                    for h in (rhn.json() or {}).get("hits") or []:
                        u = (h.get("url") or "").strip()
                        title = (h.get("title") or "").strip()
                        if not u.startswith("http") or any(s in u.lower() for s in ("github.com", "youtube.com", "news.ycombinator.com", "medium.com")):
                            continue
                        dom = urlparse(u).netloc.lower().removeprefix("www.")
                        if not dom or dom in seen_hosts:
                            continue
                        seen_hosts.add(dom)
                        cname = re.sub(r"^Show HN:\s*", "", title, flags=re.I).split(" - ")[0].split(":")[0].strip()[:42] or dom
                        results.append({
                            "company_name": cname,
                            "website": f"https://{dom}",
                            "intent_signal": f"Active HN launch (<90d, {(h.get('created_at') or '')[:10]}): {title[:110]}",
                            "active_90d": True,
                            "source": "hn_recent",
                        })
            except Exception:
                pass

            try:
                gh_q = quote_plus(f"{clean_kw} type:user followers:>10")
                rgh = await client.get(f"https://api.github.com/search/users?q={gh_q}&per_page={min(6, limit)}")
                if rgh.status_code == 200:
                    for item in ((rgh.json() or {}).get("items") or [])[:4]:
                        if len(results) >= limit:
                            break
                        ru = await client.get(item["url"])
                        if ru.status_code != 200:
                            continue
                        uj = ru.json() or {}
                        if not _is_within_days(uj.get("updated_at") or "", days=90):
                            continue
                        blog = (uj.get("blog") or "").strip()
                        if blog and not blog.startswith("http"):
                            blog = f"https://{blog}"
                        em = (uj.get("email") or "").strip().lower()
                        x_user = (uj.get("twitter_username") or "").strip()
                        if not blog and not em:
                            continue
                        dom = urlparse(blog).netloc.lower().removeprefix("www.") if blog else ""
                        if dom and dom in seen_hosts:
                            continue
                        if dom:
                            seen_hosts.add(dom)
                        sp = {"twitter": f"https://x.com/{x_user}"} if x_user else {}
                        results.append({
                            "company_name": (uj.get("company") or uj.get("name") or uj.get("login") or "").strip("@ ")[:42],
                            "decision_maker": (uj.get("name") or uj.get("login") or "").strip(),
                            "email": em,
                            "website": blog or f"https://github.com/{uj.get('login')}",
                            "social_profiles": sp,
                            "intent_signal": f"Active GitHub builder (<90d, updated {(uj.get('updated_at') or '')[:10]})",
                            "active_90d": True,
                            "source": "github_90d",
                        })
            except Exception:
                pass

        # B. Google News when:90d business catalyst RSS check (extracts named companies with recent press)
        try:
            loc_clean = re.sub(r"[^a-zA-Z0-9\s]", " ", (location or "")).strip()
            gnews_q = quote_plus(f'"{clean_kw}" {loc_clean} when:90d'.strip())
            rgn = await client.get(f"https://news.google.com/rss/search?q={gnews_q}&hl=en-US&gl=US&ceid=US:en")
            if rgn.status_code == 200 and "<item>" in rgn.text:
                root = ET.fromstring(rgn.text)
                for it in root.findall(".//item")[:6]:
                    if len(results) >= limit:
                        break
                    desc_txt = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
                    em, ext_site = _extract_email_and_site(desc_txt)
                    if not ext_site or "news.google.com" in ext_site:
                        continue
                    dom = urlparse(ext_site).netloc.lower().removeprefix("www.")
                    if dom and dom not in seen_hosts and not is_poisoned_url(ext_site):
                        seen_hosts.add(dom)
                        pub = (it.findtext("pubDate") or "")[:16]
                        title = (it.findtext("title") or "").split(" - ")[0].strip()[:42]
                        results.append({
                            "company_name": title or dom,
                            "email": em,
                            "website": ext_site,
                            "intent_signal": f"Recent 90d news catalyst ({pub}): {(it.findtext('title') or '')[:100]}",
                            "active_90d": True,
                            "source": "news_90d",
                        })
        except Exception:
            pass

    return results[:limit]


async def hunt_social_bio_leads(
    keyword: str,
    location: str = "",
    limit: int = 12,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    Multi-platform active-signal lead hunter (LinkedIn 90d, X recent, GitHub 90d,
    Hacker News 90d, Google News 90d, Instagram & Skool) prioritizing active <90d operators.
    """
    clean_kw = (keyword or "founder").strip()
    clean_loc = (location or "").strip()
    eff_mode = (mode or "auto").strip().lower()

    # Run sanctioned live platform APIs & optional 90d SERP connectors in parallel
    coros = [
        hunt_linkedin_90d_active(clean_kw, clean_loc, limit=max(4, limit // 2)),
        hunt_x_recent_signals(clean_kw, clean_loc, limit=max(4, limit // 2)),
        hunt_live_builder_and_news_signals(clean_kw, clean_loc, limit=max(4, limit // 2), mode=eff_mode),
    ]

    if eff_mode == "job_search":
        ddg_queries = [
            f'site:x.com "{clean_kw}" {clean_loc} ("hiring" OR "CTO" OR "founder") "dm" OR "email"'.strip(),
            f'site:indiehackers.com "{clean_kw}" {clean_loc} "founder"'.strip(),
        ]
    else:
        ddg_queries = [
            f'site:instagram.com "{clean_kw}" {clean_loc} "@gmail.com" OR "email"'.strip(),
            f'site:skool.com "{clean_kw}" {clean_loc}'.strip(),
            f'site:x.com "{clean_kw}" {clean_loc} "founder" OR "owner"'.strip(),
        ]

    loop = asyncio.get_running_loop()

    async def _run_q(q: str) -> List[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, ddg_search_clean, q, ("auto", "yahoo", "google", "bing"), max(12, limit), 5),
                timeout=10.0,
            )
        except Exception as e:
            print(f"[SocialBioHunter] Search notice ({q[:60]}): {e}")
            return []

    coros.extend(_run_q(q) for q in ddg_queries)
    batches = await asyncio.gather(*coros, return_exceptions=True)

    leads: List[Dict[str, Any]] = []
    seen = set()

    for batch in batches:
        if len(leads) >= limit or not isinstance(batch, list):
            break
        for item in batch:
            # Structured candidate returned by LinkedIn / X / Live Builders / News 90d
            if "source" in item and ("website" in item or "email" in item):
                dedup_k = (item.get("email") or urlparse(item.get("website") or "").netloc or "").lower()
                if not dedup_k or dedup_k in seen:
                    continue
                seen.add(dedup_k)
                leads.append(item)
                if len(leads) >= limit:
                    break
                continue

            # Raw SERP row returned by ddg_search_clean fallback
            href = (item.get("href") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("body") or "").strip()
            if is_poisoned_url(href):
                continue
            combined = f"{title} {snippet}"
            direct_email, website = _extract_email_and_site(combined)
            if not direct_email and not website:
                continue

            dedup_key = direct_email or urlparse(website).netloc.lower()
            if not dedup_key or dedup_key in seen:
                continue
            seen.add(dedup_key)

            company_guess = re.split(r"\s*(?:\(|•|\||—|–|-|:)\s*", title)[0].strip()[:45] or dedup_key
            leads.append({
                "company_name": company_guess,
                "email": direct_email,
                "website": website or href,
                "social_profile": href,
                "bio_snippet": snippet[:160],
                "source": "social_bio",
            })
            if len(leads) >= limit:
                break

    return leads
