import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from scrapers.lead_discovery import ddg_search_clean, is_poisoned_url, search_osm_leads

AGGREGATOR_HOSTS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com",
    "monster.com", "simplyhired.com", "careerbuilder.com", "talent.com",
    "jooble.org", "snagajob.com", "yelp.com", "facebook.com",
}
ATS_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com",
    "bamboohr.com", "icims.com", "myworkdayjobs.com", "taleo.net",
)


async def hunt_hiring_intent_leads(
    role_or_pain: str,
    location: str = "",
    limit: int = 12,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    Discovers companies actively hiring for bottleneck or growth roles related to the campaign offer
    (home-service dispatcher/receptionist, B2B SDR/intake coordinator, or engineering hiring).
    """
    clean_role = (role_or_pain or "operations").strip()
    clean_loc = (location or "").strip()
    eff_mode = (mode or "auto").strip().lower()
    is_restoration = (
        eff_mode == "missed_call_restoration"
        or (
            eff_mode == "auto"
            and any(k in clean_role.lower() for k in ("water", "restoration", "plumb", "hvac", "roof", "flood", "mold", "dispatch"))
        )
    )
    allow_global = (eff_mode == "job_search") or clean_loc.lower() in ("", "global", "remote", "worldwide")

    if eff_mode == "job_search":
        queries = [
            f'"{clean_role}" ("careers" OR "join our team" OR "we are hiring") {clean_loc} -site:linkedin.com -site:indeed.com'.strip(),
            f'"{clean_role}" ("engineering" OR "internship" OR "founding engineer") "apply" {clean_loc} -site:glassdoor.com -site:ziprecruiter.com'.strip(),
            f'"{clean_role}" ("about us" OR "team") "careers" {clean_loc} -site:linkedin.com'.strip(),
        ]
    elif is_restoration:
        queries = [
            f'"{clean_loc}" {clean_role} ("dispatcher" OR "intake coordinator" OR "receptionist" OR "CSR") ("careers" OR "hiring") -site:linkedin.com -site:indeed.com'.strip(),
            f'"{clean_loc}" {clean_role} ("office manager" OR "customer service representative") "apply" -site:glassdoor.com -site:ziprecruiter.com'.strip(),
            f'"{clean_loc}" {clean_role} ("we are hiring" OR "join our team") "24/7" -site:linkedin.com'.strip(),
        ]
    else:
        queries = [
            f'"{clean_role}" ("SDR" OR "intake coordinator" OR "receptionist" OR "account executive") {clean_loc} ("careers" OR "hiring") -site:linkedin.com -site:indeed.com'.strip(),
            f'"{clean_role}" ("open roles" OR "join our team") {clean_loc} -site:glassdoor.com -site:ziprecruiter.com'.strip(),
            f'"{clean_role}" "careers" "contact" {clean_loc} -site:linkedin.com'.strip(),
        ]

    loop = asyncio.get_running_loop()
    discovered: List[Dict[str, Any]] = []
    seen_hosts = set()

    async def _run_q(q: str) -> List[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: ddg_search_clean(
                        q,
                        backends=("auto", "yahoo", "google", "bing"),
                        max_results=max(15, limit * 2),
                        timeout=6,
                        region="us-en",
                        allow_global=allow_global,
                    ),
                ),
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
            if not href or not title or is_poisoned_url(href, allow_global=allow_global):
                continue

            parsed = urlparse(href)
            host = (parsed.netloc or "").lower().removeprefix("www.")
            if not host or any(agg in host for agg in AGGREGATOR_HOSTS):
                continue

            if any(ats in host for ats in ATS_HOSTS):
                continue
            company_hint = re.split(r"\s*(?:\||—|–|-|:)\s*", title)[0].strip()[:45]

            if not host or host in seen_hosts or len(company_hint) < 2:
                continue
            seen_hosts.add(host)

            sn_low = f"{title} {snippet}".lower()
            matched_role = next(
                (r for r in ("dispatcher", "intake coordinator", "receptionist", "sdr", "account executive", "csr", "office manager") if r in sn_low),
                clean_role,
            )
            website = f"{parsed.scheme or 'https'}://{parsed.netloc}"
            discovered.append({
                "company_name": company_hint,
                "website": website,
                "title": title,
                "intent_signal": f"Bottleneck hiring ({matched_role}): {snippet[:140]}",
                "source": "hiring_intent",
            })
            if len(discovered) >= limit:
                break

    if clean_loc and len(discovered) < limit and eff_mode != "job_search":
        try:
            role_low = clean_role.lower()
            osm_query = (
                "water damage restoration"
                if (is_restoration and any(r in role_low for r in ("dispatcher", "intake", "receptionist", "csr", "coordinator", "office manager")))
                else clean_role
            )
            osm_hits = await search_osm_leads(osm_query, clean_loc, limit=max(4, limit - len(discovered)), allow_global=allow_global)
            for oh in osm_hits:
                w = (oh.get("website") or "").strip()
                parsed = urlparse(w)
                host = (parsed.netloc or "").lower().removeprefix("www.")
                if not host or host in seen_hosts or is_poisoned_url(w, allow_global=allow_global):
                    continue
                seen_hosts.add(host)
                discovered.append({
                    "company_name": oh.get("company_name") or host,
                    "website": f"{parsed.scheme or 'https'}://{parsed.netloc}",
                    "title": oh.get("company_name") or "",
                    "intent_signal": f"Local {clean_role} operator in {clean_loc} (capacity expansion)",
                    "source": "hiring_intent",
                })
                if len(discovered) >= limit:
                    break
        except Exception:
            pass

    return discovered
