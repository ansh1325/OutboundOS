import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from ddgs import DDGS

AGGREGATOR_HOSTS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com",
    "monster.com", "simplyhired.com", "careerbuilder.com", "talent.com",
    "jooble.org", "snagajob.com", "yelp.com", "facebook.com",
}


async def hunt_hiring_intent_leads(
    role_or_pain: str,
    location: str = "",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """
    Discovers companies actively hiring for a role/pain related to the campaign offer
    (high-intent signal: active budget & urgent operational need).
    """
    clean_role = (role_or_pain or "operations").strip()
    clean_loc = (location or "").strip()

    queries = [
        f'"{clean_role}" "hiring" {clean_loc} careers OR "about us"'.strip(),
        f'site:boards.greenhouse.io "{clean_role}" {clean_loc}'.strip(),
        f'site:jobs.lever.co "{clean_role}" {clean_loc}'.strip(),
    ]

    loop = asyncio.get_running_loop()
    discovered: List[Dict[str, Any]] = []
    seen_hosts = set()

    for q in queries:
        if len(discovered) >= limit:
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

            rows = await asyncio.wait_for(loop.run_in_executor(None, _run), timeout=14.0)
            for item in rows:
                href = (item.get("href") or "").strip()
                title = (item.get("title") or "").strip()
                snippet = (item.get("body") or "").strip()
                if not href or not title:
                    continue

                parsed = urlparse(href)
                host = (parsed.netloc or "").lower().removeprefix("www.")
                if not host or any(agg in host for agg in AGGREGATOR_HOSTS):
                    continue

                # For Greenhouse / Lever job boards, resolve slug as company hint; otherwise keep company site
                company_hint = ""
                website = href
                if "greenhouse.io" in host or "lever.co" in host:
                    parts = [p for p in parsed.path.split("/") if p]
                    if parts:
                        company_hint = parts[0].replace("-", " ").title()
                        website = f"https://{re.sub(r'[^a-z0-9]', '', parts[0].lower())}.com"
                        host = urlparse(website).netloc.lower()
                else:
                    company_hint = re.split(r"\s*(?:\||—|–|-|:)\s*", title)[0].strip()[:45]

                if not host or host in seen_hosts or len(company_hint) < 2:
                    continue
                seen_hosts.add(host)

                discovered.append({
                    "company_name": company_hint,
                    "website": website,
                    "title": title,
                    "intent_signal": f"Hiring signal ({clean_role}): {snippet[:140]}",
                    "source": "hiring_intent",
                })
                if len(discovered) >= limit:
                    break
        except Exception as e:
            print(f"[IntentHunter] Search notice ({q}): {e}")
        await asyncio.sleep(1.0)

    return discovered
