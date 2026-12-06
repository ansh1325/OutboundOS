import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from ddgs import DDGS

EXCLUDED_HOSTS = {
    "yelp.com", "angi.com", "bbb.org", "thumbtack.com", "homeadvisor.com",
    "yellowpages.com", "facebook.com", "instagram.com", "linkedin.com",
    "reddit.com", "porch.com", "nextdoor.com", "mapquest.com", "google.com",
    "bing.com", "youtube.com",
}


async def hunt_buying_signal_leads(
    niche: str,
    location: str = "",
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """
    Hunts local businesses showing public missed-call / slow-callback friction
    or active emergency service demand (higher conversion signal than cold directories).
    """
    clean_niche = (niche or "water damage restoration").strip()
    clean_loc = (location or "").strip()

    queries = [
        f'{clean_niche} {clean_loc} "24/7" OR "after hours" "contact"'.strip(),
        f'"{clean_loc}" {clean_niche} "went to voicemail" OR "never called back"'.strip() if clean_loc else f'{clean_niche} "never called back" OR "went to voicemail"',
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
                if not host or any(ex in host for ex in EXCLUDED_HOSTS):
                    continue
                if host in seen_hosts:
                    continue
                seen_hosts.add(host)

                company_hint = re.split(r"\s*(?:\||—|–|-|:)\s*", title)[0].strip()[:42]
                if len(company_hint) < 3:
                    continue

                sig_type = "Missed-call review friction" if any(k in snippet.lower() for k in ("voicemail", "called back", "no answer")) else "Active 24/7 emergency demand"
                discovered.append({
                    "company_name": company_hint,
                    "website": f"{parsed.scheme or 'https'}://{parsed.netloc}",
                    "title": title,
                    "intent_signal": f"{sig_type}: {snippet[:140]}",
                    "source": "buying_signal",
                })
                if len(discovered) >= limit:
                    break
        except Exception as e:
            print(f"[BuyingSignalHunter] Notice ({q[:50]}): {e}")
        await asyncio.sleep(0.5)

    return discovered
