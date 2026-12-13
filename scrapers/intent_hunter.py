import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from scrapers.lead_discovery import ddg_search_clean, is_poisoned_url

AGGREGATOR_HOSTS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com",
    "monster.com", "simplyhired.com", "careerbuilder.com", "talent.com",
    "jooble.org", "snagajob.com", "yelp.com", "facebook.com",
}


async def hunt_hiring_intent_leads(
    role_or_pain: str,
    location: str = "",
    limit: int = 12,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    Discovers companies actively hiring for a role/pain related to the campaign offer
    (high-intent signal: active budget, open team bandwidth, or active engineering growth).
    """
    clean_role = (role_or_pain or "operations").strip()
    clean_loc = (location or "").strip()
    eff_mode = (mode or "auto").strip().lower()

    if eff_mode == "job_search":
        queries = [
            f'"{clean_role}" ("careers" OR "join our team" OR "we are hiring") {clean_loc} -site:linkedin.com -site:indeed.com'.strip(),
            f'"{clean_role}" ("engineering" OR "internship" OR "founding engineer") "apply" {clean_loc} -site:glassdoor.com -site:ziprecruiter.com'.strip(),
            f'"{clean_role}" ("about us" OR "team") "careers" {clean_loc} -site:linkedin.com'.strip(),
        ]
    else:
        queries = [
            f'"{clean_role}" "hiring" {clean_loc} careers OR "about us" -site:linkedin.com -site:indeed.com'.strip(),
            f'"{clean_role}" ("open roles" OR "join our team") {clean_loc} -site:glassdoor.com -site:ziprecruiter.com'.strip(),
            f'"{clean_role}" "careers" "contact" {clean_loc} -site:linkedin.com'.strip(),
        ]

    loop = asyncio.get_running_loop()
    discovered: List[Dict[str, Any]] = []
    seen_hosts = set()

    async def _run_q(q: str) -> List[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, ddg_search_clean, q, ("yahoo", "bing"), max(15, limit * 2), 6),
                timeout=14.0,
            )
        except Exception as e:
            print(f"[IntentHunter] Search notice ({q[:60]}): {e}")
            return []

    batches = await asyncio.gather(*[_run_q(q) for q in queries])
    for rows in batches:
        if len(discovered) >= limit:
            break
        for item in rows:
            href = (item.get("href") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("body") or "").strip()
            if not href or not title or is_poisoned_url(href):
                continue

            parsed = urlparse(href)
            host = (parsed.netloc or "").lower().removeprefix("www.")
            if not host or any(agg in host for agg in AGGREGATOR_HOSTS):
                continue

            # Skip standalone third-party ATS host domains without direct company website
            if "greenhouse.io" in host or "lever.co" in host or "ashbyhq.com" in host or "workable.com" in host:
                continue
            company_hint = re.split(r"\s*(?:\||—|–|-|:)\s*", title)[0].strip()[:45]

            if not host or host in seen_hosts or len(company_hint) < 2:
                continue
            seen_hosts.add(host)

            website = f"{parsed.scheme or 'https'}://{parsed.netloc}"
            discovered.append({
                "company_name": company_hint,
                "website": website,
                "title": title,
                "intent_signal": f"Hiring signal ({clean_role}): {snippet[:140]}",
                "source": "hiring_intent",
            })
            if len(discovered) >= limit:
                break

    return discovered
