import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from scrapers.lead_discovery import ddg_search_clean, is_poisoned_url

EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
URL_RE = re.compile(r"https?://[^\s)\"'>]+", re.IGNORECASE)
SOCIAL_ROOTS = ("instagram.com", "x.com", "twitter.com", "tiktok.com", "skool.com", "facebook.com", "linkedin.com", "github.com")


async def hunt_social_bio_leads(
    keyword: str,
    location: str = "",
    limit: int = 12,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    Discovers public Instagram, X, Skool, IndieHackers, and GitHub bio leads.
    Extracts direct bio emails or links to company websites for downstream verification.
    """
    clean_kw = (keyword or "founder").strip()
    clean_loc = (location or "").strip()
    eff_mode = (mode or "auto").strip().lower()

    if eff_mode == "job_search":
        queries = [
            f'site:x.com "{clean_kw}" {clean_loc} ("hiring" OR "CTO" OR "founder") "dm" OR "email"'.strip(),
            f'site:github.com "{clean_kw}" ("hiring" OR "careers" OR "contact") "@"'.strip(),
            f'site:indiehackers.com "{clean_kw}" {clean_loc} "founder"'.strip(),
        ]
    else:
        queries = [
            f'site:instagram.com "{clean_kw}" {clean_loc} "@gmail.com" OR "email"'.strip(),
            f'site:skool.com "{clean_kw}" {clean_loc}'.strip(),
            f'site:x.com "{clean_kw}" {clean_loc} "founder" OR "owner"'.strip(),
        ]

    loop = asyncio.get_running_loop()
    leads: List[Dict[str, Any]] = []
    seen = set()

    async def _run_q(q: str) -> List[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, ddg_search_clean, q, ("yahoo", "bing"), max(15, limit * 2), 6),
                timeout=14.0,
            )
        except Exception as e:
            print(f"[SocialBioHunter] Search notice ({q[:60]}): {e}")
            return []

    batches = await asyncio.gather(*[_run_q(q) for q in queries])
    for rows in batches:
        if len(leads) >= limit:
            break
        for item in rows:
            href = (item.get("href") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("body") or "").strip()
            if is_poisoned_url(href):
                continue
            combined = f"{title} {snippet}"

            emails = [e.lower().rstrip(".,;:!?") for e in EMAIL_RE.findall(combined)]
            ext_urls = [
                u.rstrip(".,;:!?")
                for u in URL_RE.findall(combined)
                if not any(s in u.lower() for s in SOCIAL_ROOTS)
            ]

            direct_email = emails[0] if emails else ""
            website = ext_urls[0] if ext_urls else ""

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
