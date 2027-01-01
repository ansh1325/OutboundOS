import asyncio
import re
from typing import List, Dict, Any
from urllib.parse import urlparse
from scrapers.lead_discovery import ddg_search_clean, is_poisoned_url, search_osm_leads

EXCLUDED_HOSTS = {
    "yelp.com", "angi.com", "bbb.org", "thumbtack.com", "homeadvisor.com",
    "yellowpages.com", "facebook.com", "instagram.com", "linkedin.com",
    "reddit.com", "porch.com", "nextdoor.com", "mapquest.com", "google.com",
    "bing.com", "youtube.com", "meesho.com", "meesho.io", "whatsapp.com",
    "kick.com", "flipkart.com", "indiamart.com", "justdial.com", "sulekha.com",
    "tradeindia.com", "protean-tinpan.com", "pmsuryaghar.gov.in", "stackoverflow.com",
    "firstpost.com", "timesofindia.com", "indiatimes.com", "ndtv.com",
    "hindustantimes.com", "indianexpress.com", "rediff.com",
    "panasonic.com", "samsung.com", "lg.com", "sony.com", "whirlpool.com",
    "honeywell.com", "bosch.com", "kohler.com", "homedepot.com", "lowes.com",
    "walmart.com", "amazon.com", "costco.com", "target.com", "wayfair.com",
    "zipappointments.com", "calendly.com", "zendesk.com", "freshdesk.com",
    "trackoutages.com",
    "hubspot.com", "salesforce.com", "servicetitan.com", "housecallpro.com", "jobber.com",
    "sec.gov", "wikipedia.org", "bloomberg.com", "reuters.com", "forbes.com",
    "crunchbase.com", "g2.com", "capterra.com",
    "wixsite.com", "weebly.com", "godaddysites.com", "square.site", "blogspot.com", "wordpress.com", "sites.google.com",
}


async def hunt_buying_signal_leads(
    niche: str,
    location: str = "",
    limit: int = 8,
    mode: str = "auto",
) -> List[Dict[str, Any]]:
    """
    Hunts target organizations showing mode-relevant public buying/growth/hiring signals:
    - Restoration / home-service mode: missed-call / after-hours emergency demand
    - Job search mode: engineering teams / hiring / product launches
    - General B2B mode: pricing / book-demo / scaling / service signals
    """
    clean_niche = (niche or "").strip()
    if not clean_niche:
        return []
    clean_loc = (location or "").strip()
    eff_mode = (mode or "auto").strip().lower()
    is_restoration = (
        eff_mode == "missed_call_restoration"
        or (eff_mode == "auto" and any(k in clean_niche.lower() for k in ("water damage", "restoration", "flood", "mold", "plumb", "hvac", "roof")))
    )
    allow_global = (eff_mode == "job_search") or clean_loc.lower() in ("", "global", "remote", "worldwide")

    if is_restoration:
        queries = [
            f'"{clean_loc}" {clean_niche} ("24/7 emergency" OR "after hours") ("contact" OR "owner")'.strip(),
            f'"{clean_loc}" {clean_niche} ("went to voicemail" OR "never called back" OR "missed call")'.strip() if clean_loc else f'{clean_niche} "never called back" OR "went to voicemail"',
            f'"{clean_loc}" ("burst pipe" OR "water mitigation") "family owned" "emergency"'.strip(),
        ]
    elif eff_mode == "job_search":
        queries = [
            f'"{clean_niche}" {clean_loc} "engineering" OR "careers" OR "join our team"'.strip(),
            f'"{clean_niche}" {clean_loc} "hiring" ("founding engineer" OR "intern" OR "backend")'.strip(),
        ]
    else:
        queries = [
            f'{clean_niche} {clean_loc} ("pricing" OR "book a demo" OR "schedule consultation" OR "request a quote")'.strip(),
            f'{clean_niche} {clean_loc} ("intake coordinator" OR "receptionist" OR "SDR") "hiring"'.strip(),
            f'{clean_niche} {clean_loc} "case study" OR "clients" OR "about us"'.strip(),
        ]

    loop = asyncio.get_running_loop()
    discovered: List[Dict[str, Any]] = []
    seen_hosts = set()

    async def _run_query(q: str) -> List[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, lambda: ddg_search_clean(q, backends=("auto", "yahoo", "google", "bing"), max_results=max(15, limit * 2), timeout=6, region="us-en", allow_global=allow_global)),
                timeout=14.0,
            )
        except Exception as e:
            print(f"[BuyingSignalHunter] Notice ({q[:50]}): {e}")
            return []

    batches = await asyncio.gather(*[_run_query(q) for q in queries])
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
            if not host or any(ex in host for ex in EXCLUDED_HOSTS) or host.endswith((".gov.in", ".nic.in", ".co.in", ".in")):
                continue
            if is_restoration and any(
                c_off in f"{title} {host} {snippet}".lower()
                for c_off in ("counseling", "counselor", "psychotherap", "therapist", "massage therapy", "physical therapy", "muscle restoration", "mental health")
            ):
                continue
            if is_restoration and any(
                off in f"{title} {host} {snippet}".lower()
                for off in ("carpet clean", "surplus clean", "furniture restoration", "water softener", "water filtration", "reverse osmosis", "backflow test", "janitorial", "maid service", "water outage", "outage report", "claims management", "restoration billing", "xactimate billing")
            ) and "water damage" not in f"{title} {snippet}".lower():
                continue
            if host in seen_hosts:
                continue
            seen_hosts.add(host)

            company_hint = re.split(r"\s*(?:\||—|–|-|:)\s*", title)[0].strip()[:42]
            if len(company_hint) < 3:
                continue

            sn_low = snippet.lower()
            if is_restoration:
                sig_type = "Missed-call review friction" if any(k in sn_low for k in ("voicemail", "called back", "no answer")) else "Active 24/7 emergency demand"
            elif eff_mode == "job_search":
                sig_type = "Active engineering/team growth" if any(k in sn_low for k in ("hiring", "engineer", "careers", "intern")) else "Active product team"
            else:
                if any(k in sn_low for k in ("intake", "receptionist", "sdr", "coordinator", "hiring")):
                    sig_type = "Intake / sales team bottleneck"
                elif any(k in sn_low for k in ("demo", "pricing", "consultation", "quote", "clients", "book")):
                    sig_type = "Active growth / conversion funnel"
                else:
                    sig_type = f"Active ICP signal ({clean_niche[:24]})"

            discovered.append({
                "company_name": company_hint,
                "website": f"{parsed.scheme or 'https'}://{parsed.netloc}",
                "title": title,
                "intent_signal": f"{sig_type}: {snippet[:140]}",
                "source": "buying_signal",
            })
            if len(discovered) >= limit:
                break

    if clean_loc and len(discovered) < limit and eff_mode != "job_search":
        try:
            osm_hits = await search_osm_leads(clean_niche, clean_loc, limit=max(4, limit - len(discovered)), allow_global=allow_global)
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
                    "intent_signal": f"Local geo-verified {clean_niche} operator in {clean_loc}",
                    "source": "buying_signal",
                })
                if len(discovered) >= limit:
                    break
        except Exception:
            pass

    return discovered
