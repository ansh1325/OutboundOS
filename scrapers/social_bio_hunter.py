import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from ddgs import DDGS

EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
URL_RE = re.compile(r"https?://[^\s)\"'>]+", re.IGNORECASE)
SOCIAL_ROOTS = ("instagram.com", "x.com", "twitter.com", "tiktok.com", "skool.com", "facebook.com", "linkedin.com")


async def hunt_social_bio_leads(
    keyword: str,
    location: str = "",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """
    Discovers public Instagram, X, TikTok, and Skool community leads from bio/snippet searches.
    Extracts direct bio emails or links to company websites for downstream verification.
    """
    clean_kw = (keyword or "agency").strip()
    clean_loc = (location or "").strip()

    queries = [
        f'site:instagram.com "{clean_kw}" {clean_loc} "@gmail.com" OR "email"'.strip(),
        f'site:skool.com "{clean_kw}" {clean_loc}'.strip(),
        f'site:x.com "{clean_kw}" {clean_loc} "founder" OR "owner"'.strip(),
    ]

    loop = asyncio.get_running_loop()
    leads: List[Dict[str, Any]] = []
    seen = set()

    for q in queries:
        if len(leads) >= limit:
            break
        try:
            def _run(query=q):
                for backend_name in ("yahoo", "bing"):
                    try:
                        with DDGS(timeout=5) as ddg:
                            raw = list(ddg.text(query, backend=backend_name, max_results=15))
                            res = [
                                r for r in raw
                                if "bing.com/aclick" not in (r.get("href") or "").lower()
                                and "googleadservices.com" not in (r.get("href") or "").lower()
                            ]
                            if res:
                                return res
                    except Exception:
                        continue
                return []

            rows = await loop.run_in_executor(None, _run)
            for item in rows:
                href = (item.get("href") or "").strip()
                title = (item.get("title") or "").strip()
                snippet = (item.get("body") or "").strip()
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
        except Exception as e:
            print(f"[SocialBioHunter] Search notice ({q}): {e}")
        await asyncio.sleep(1.0)

    return leads
