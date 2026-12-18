import re
import asyncio
import httpx
from typing import List, Dict, Any, Tuple
from urllib.parse import quote, urlparse, urlsplit, urlunsplit, parse_qsl, urlencode
from ddgs import DDGS

PHONE_REGEX = re.compile(r'(\+?1?[-.\s]?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4})')
RATING_REGEX = re.compile(r'([0-5]\.[0-9])\s*(?:★|stars?|\/5)', re.IGNORECASE)
REVIEWS_REGEX = re.compile(r'([0-9]{1,4})\s*(?:reviews?|ratings?)', re.IGNORECASE)

POISON_SERP_HOSTS = (
    "wikipedia.org", "wikimedia.org", "wiktionary.org", "wikihow.com",
    "britannica.com", "merriam-webster.com", "dictionary.com",
    "dictionary.cambridge.org", "cambridge.org", "thefreedictionary.com",
    "usgs.gov", "wmo.int", "nist.gov", "epa.gov", "cdc.gov",
    "nasa.gov", "noaa.gov", "nih.gov",
    "meesho.com", "meesho.io", "pmsuryaghar.gov.in", "protean-tinpan.com",
    "whatsapp.com", "kick.com", "flipkart.com", "indiamart.com",
    "justdial.com", "sulekha.com", "tradeindia.com", "gov.in", "nic.in",
    "firstpost.com", "timesofindia.com", "indiatimes.com", "ndtv.com",
    "hindustantimes.com", "indianexpress.com", "rediff.com", "news18.com",
    "livemint.com", "moneycontrol.com", "business-standard.com",
    "financialexpress.com", "myntra.com", "nykaa.com", "zomato.com",
    "swiggy.com", "paytm.com", "naukri.com", "shiksha.com",
    "byjus.com", "vedantu.com", "in.search.yahoo.com",
)

NON_US_TLD_SUFFIXES = (
    ".in", ".co.in", ".gov.in", ".nic.in", ".org.in", ".ac.in", ".edu.in",
    ".pk", ".bd", ".ng", ".ru", ".cn", ".uk", ".de", ".fr", ".br", ".au", ".ph", ".za", ".vn", ".id",
)

_INDIA_POLLUTION_TOKENS = (
    "meesho", "pmsuryaghar", "surya ghar", "yojana", "firstpost",
    "indiamart", "justdial", "sulekha", "flipkart", "crore", "lakh",
)

NON_BUSINESS_HOSTS = {
    "wikipedia.org", "tripadvisor.com", "reddit.com", "facebook.com",
    "instagram.com", "youtube.com", "yelp.com", "mapquest.com",
}


def is_poisoned_url(href: str, allow_global: bool = False) -> bool:
    """Return True if href points to an encyclopedia, dictionary, Indian/off-region portal, or bot-trap host."""
    raw = (href or "").strip()
    if raw.startswith("/"):
        return True
    try:
        host = urlparse(raw).netloc.lower().removeprefix("www.")
    except Exception:
        return False
    if not host:
        return True
    if any(host == p or host.endswith("." + p) for p in POISON_SERP_HOSTS):
        return True
    if (not allow_global) and (host.startswith("in.") or any(host.endswith(suf) for suf in NON_US_TLD_SUFFIXES)):
        return True
    return False


def is_poisoned_serp_batch(rows: List[Dict[str, Any]], allow_global: bool = False) -> bool:
    """Detect degraded SERP batches dominated by Wikipedia, Indian IP redirects, /go/v1 stubs, or single-domain spam."""
    sample = [r for r in (rows or [])[:10] if (r.get("href") or "").strip()]
    if not sample:
        return False
    poison_cnt = sum(1 for r in sample if is_poisoned_url(r.get("href") or "", allow_global=allow_global))
    if poison_cnt >= max(1, (len(sample) + 1) // 2):
        return True
    if not allow_global:
        india_hits = sum(
            1 for r in sample
            if any(tok in f"{r.get('href', '')} {r.get('title', '')} {r.get('body', '')}".lower() for tok in _INDIA_POLLUTION_TOKENS)
        )
        if india_hits >= 2:
            return True
    # Reject bot-trapped / hijacked SERPs where >=3 results collapse onto one unrelated root domain (e.g. youtube.com, stackoverflow.com)
    root_counts: Dict[str, int] = {}
    for r in sample:
        try:
            host = urlparse(r.get("href") or "").netloc.lower().removeprefix("www.")
            parts = [p for p in host.split(".") if p]
            root = ".".join(parts[-2:]) if len(parts) >= 2 else host
            if root:
                root_counts[root] = root_counts.get(root, 0) + 1
                if root_counts[root] >= 3 and len(sample) >= 4:
                    return True
        except Exception:
            continue
    return False


def sanitize_website_url(href: str) -> str:
    """Strip tracking query parameters (utm_*, gclid, fbclid, etc.) while preserving paths."""
    raw = (href or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw
        drop_prefixes = ("utm_", "gad_", "hsa_")
        drop_keys = {"gclid", "fbclid", "msclkid", "yclid", "mc_cid", "mc_eid", "_ga", "_gl", "ref", "srsltid"}
        kept = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith(drop_prefixes) and k.lower() not in drop_keys
        ]
        clean_query = urlencode(kept, doseq=True)
        clean_path = parts.path or "/"
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), clean_path, clean_query, ""))
    except Exception:
        return raw


def filter_clean_serp_rows(raw_rows: List[Dict[str, Any]], allow_global: bool = False) -> List[Dict[str, Any]]:
    """Filter ads, relative/redirect junk, and poisoned/regional URLs from SERP rows."""
    out: List[Dict[str, Any]] = []
    seen_urls = set()
    for r in raw_rows or []:
        href = sanitize_website_url(r.get("href") or "")
        hl = href.lower()
        if not hl.startswith(("http://", "https://")):
            continue
        if any(bad in hl for bad in ("bing.com/aclick", "googleadservices.com", "r.search.yahoo.com", "in.search.yahoo.com", "yahoo.com/preferences")):
            continue
        if is_poisoned_url(href, allow_global=allow_global):
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        item = dict(r)
        item["href"] = href
        out.append(item)
    return out


def ddg_search_clean(
    query: str,
    backends: Tuple[str, ...] = ("bing", "yahoo", "duckduckgo"),
    max_results: int = 15,
    timeout: int = 5,
    region: str = "us-en",
    allow_global: bool = False,
) -> List[Dict[str, Any]]:
    """Run DDGS text search across backends, automatically discarding degraded Wikipedia, regional India, and bot-trap batches."""
    for backend_name in backends:
        try:
            with DDGS(timeout=timeout) as ddg:
                try:
                    raw = list(ddg.text(query, region=region, backend=backend_name, max_results=max_results))
                except TypeError:
                    raw = list(ddg.text(query, backend=backend_name, max_results=max_results))
                if not raw or is_poisoned_serp_batch(raw, allow_global=allow_global):
                    continue
                clean = filter_clean_serp_rows(raw, allow_global=allow_global)
                if clean:
                    return clean
        except Exception:
            continue
    return []


async def search_leads(query: str, location: str = "", limit: int = 10) -> List[Dict[str, Any]]:
    """
    Discovers targeted leads using multiple free/open data sources:
    1. Search API (via free ddgs with poisoned-batch protection)
    2. Playwright Google Maps (when location is provided and leads < limit)
    3. OpenStreetMap Nominatim API fallback
    """
    leads: List[Dict[str, Any]] = []
    seen_hosts = set()
    full_query = f"{query} {location}".strip()

    # 1. Try fast search backends with poisoned-batch rejection
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()
        ddg_results = await loop.run_in_executor(
            None, ddg_search_clean, full_query, ("yahoo", "bing", "duckduckgo"), limit * 2, 8
        )

        for item in ddg_results:
            title = (item.get("title") or "").strip()
            href = (item.get("href") or "").strip()
            body = (item.get("body") or "").strip()

            if not title or not href:
                continue

            host = urlparse(href).netloc.lower().removeprefix("www.")
            if not host or is_poisoned_url(href) or any(dom in host for dom in NON_BUSINESS_HOSTS):
                continue
            if host in seen_hosts:
                continue

            company_name = title.split(" - ")[0].split(" | ")[0].split(": ")[0].strip()
            if not company_name or len(company_name) < 2:
                continue
            if len(company_name) > 50:
                company_name = company_name[:45]

            seen_hosts.add(host)
            phone_match = PHONE_REGEX.search(body)
            real_phone = phone_match.group(0).strip() if phone_match else ""
            rating_match = RATING_REGEX.search(body)
            real_rating = float(rating_match.group(1)) if rating_match else 0.0
            review_match = REVIEWS_REGEX.search(body)
            real_reviews = int(review_match.group(1)) if review_match else 0

            leads.append({
                "company_name": company_name,
                "website": href,
                "phone": real_phone,
                "location": location or "Global",
                "rating": real_rating,
                "review_count": real_reviews,
                "source": "web_search",
                "snippet": body[:200],
            })
            if len(leads) >= limit:
                break
    except Exception as e:
        print(f"[LeadDiscovery] DDGS search notice: {e}")

    # 2. Try Google Maps Playwright when location is present and leads < limit
    if len(leads) < limit and location:
        try:
            from core.lead_replenisher import search_google_maps_contractors
            parts = [p.strip() for p in location.split(",")]
            c_val = parts[0] if parts else location
            s_val = parts[1] if len(parts) > 1 else ""
            maps_hits = await search_google_maps_contractors(
                [{"query": full_query, "city": c_val, "state": s_val, "full_loc": location}],
                existing_domains=seen_hosts,
                max_total=limit - len(leads),
                timeout_sec=20.0,
            )
            for mh in maps_hits:
                dom = mh.get("domain") or ""
                if dom and dom not in seen_hosts:
                    seen_hosts.add(dom)
                    leads.append({
                        "company_name": mh["company_name"],
                        "website": mh["website"],
                        "phone": mh.get("phone", ""),
                        "location": mh.get("location") or location,
                        "rating": mh.get("rating", 0.0),
                        "review_count": mh.get("review_count", 0),
                        "source": "google_maps",
                    })
                    if len(leads) >= limit:
                        break
        except Exception as e:
            print(f"[LeadDiscovery] Maps search notice: {e}")

    # 3. Try OpenStreetMap Nominatim API if still below limit
    if len(leads) < limit and location:
        try:
            osm_leads = await search_osm_leads(query, location, limit=limit - len(leads))
            for l in osm_leads:
                host = urlparse(l.get("website") or "").netloc.lower().removeprefix("www.")
                if l.get("company_name") and l.get("website") and host not in seen_hosts:
                    seen_hosts.add(host)
                    leads.append(l)
        except Exception as e:
            print(f"[LeadDiscovery] OSM search notice: {e}")

    return leads[:limit]


async def search_osm_leads(niche: str, city: str, limit: int = 5, allow_global: bool = True) -> List[Dict[str, Any]]:
    """Free OpenStreetMap Nominatim lookup (works across US and international locations)."""
    city_clean = re.sub(r",?\s+[A-Z]{2}$", "", (city or "").strip()).strip()
    if not city_clean or city_clean.lower() in ("global", "remote", "worldwide"):
        return []

    niche_clean = (niche or "").strip()
    if not niche_clean:
        return []
    queries = [f"{niche_clean} {city_clean}"]
    if "water" in niche_clean.lower():
        queries.append(f"restoration {city_clean}")

    is_us_city = bool(re.search(r",\s*[A-Z]{2}$", (city or "").strip()) or "united states" in (city or "").lower() or not allow_global)
    country_param = "&countrycodes=us" if is_us_city else ""

    results: List[Dict[str, Any]] = []
    seen_hosts = set()
    headers = {"User-Agent": "OutboundOS-LeadDiscovery/1.0"}
    try:
        async with httpx.AsyncClient(timeout=8.0, headers=headers) as client:
            for q in queries:
                if len(results) >= limit:
                    break
                url = (
                    f"https://nominatim.openstreetmap.org/search?q={quote(q)}"
                    f"&format=jsonv2&extratags=1{country_param}&limit=10"
                )
                resp = await client.get(url)
                if resp.status_code != 200:
                    continue
                for el in resp.json() or []:
                    tags = el.get("extratags") or {}
                    raw_name = (tags.get("name") or (el.get("display_name") or "").split(",")[0]).strip()
                    website = sanitize_website_url(
                        tags.get("website") or tags.get("contact:website") or tags.get("url") or ""
                    )
                    if not raw_name or len(raw_name) < 3 or not website.startswith(("http://", "https://")):
                        continue
                    if is_poisoned_url(website):
                        continue
                    host = urlparse(website).netloc.lower().removeprefix("www.")
                    if not host or host in seen_hosts or any(ex in host for ex in NON_BUSINESS_HOSTS):
                        continue
                    seen_hosts.add(host)
                    phone = tags.get("phone") or tags.get("contact:phone") or ""
                    results.append({
                        "company_name": raw_name,
                        "website": website,
                        "phone": phone,
                        "location": city,
                        "rating": 0.0,
                        "review_count": 0,
                        "source": "openstreetmap",
                    })
                    if len(results) >= limit:
                        break
    except Exception:
        pass
    return results

def _generate_seed_leads(niche: str, location: str, count: int) -> List[Dict[str, Any]]:
    """Deprecated synthetic placeholder generator disabled to guarantee real verified domains only."""
    return []
