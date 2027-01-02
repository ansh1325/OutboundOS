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
    backends: Tuple[str, ...] = ("auto", "yahoo", "google", "bing", "duckduckgo"),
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
                organic_raw = [
                    r for r in (raw or [])
                    if not any(ad in str(r.get("href") or "").lower() for ad in ("bing.com/aclick", "googleadservices.com"))
                ]
                if not organic_raw or is_poisoned_serp_batch(organic_raw, allow_global=allow_global):
                    continue
                clean = filter_clean_serp_rows(organic_raw, allow_global=allow_global)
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
            None, ddg_search_clean, full_query, ("auto", "yahoo", "google", "bing", "duckduckgo"), limit * 2, 8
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


_OVERPASS_CITY_COORDS: Dict[str, Tuple[float, float]] = {
    "austin": (30.2672, -97.7431),
    "dallas": (32.7767, -96.7970),
    "houston": (29.7604, -95.3698),
    "san antonio": (29.4241, -98.4936),
    "new york": (40.7128, -74.0060),
    "brooklyn": (40.6782, -73.9442),
    "chicago": (41.8781, -87.6298),
    "miami": (25.7617, -80.1918),
    "orlando": (28.5383, -81.3792),
    "tampa": (27.9506, -82.4572),
    "atlanta": (33.7490, -84.3880),
    "charlotte": (35.2271, -80.8431),
    "raleigh": (35.7796, -78.6382),
    "nashville": (36.1627, -86.7816),
    "denver": (39.7392, -104.9903),
    "boulder": (40.0150, -105.2705),
    "salt lake city": (40.7608, -111.8910),
    "phoenix": (33.4484, -112.0740),
    "scottsdale": (33.4942, -111.9261),
    "los angeles": (34.0522, -118.2437),
    "san diego": (32.7157, -117.1611),
    "san francisco": (37.7749, -122.4194),
    "san jose": (37.3382, -121.8863),
    "seattle": (47.6062, -122.3321),
    "portland": (45.5152, -122.6784),
    "boston": (42.3601, -71.0589),
    "philadelphia": (39.9526, -75.1652),
    "pittsburgh": (40.4406, -79.9959),
    "washington": (38.9072, -77.0369),
    "minneapolis": (44.9778, -93.2650),
    "indianapolis": (39.7684, -86.1581),
    "columbus": (39.9612, -82.9988),
    "kansas city": (39.0997, -94.5786),
    "st. louis": (38.6270, -90.1994),
    "st louis": (38.6270, -90.1994),
    "new orleans": (29.9511, -90.0715),
    "las vegas": (36.1699, -115.1398),
    "sacramento": (38.5816, -121.4944),
    "detroit": (42.3314, -83.0458),
    "cleveland": (41.4993, -81.6944),
    "cincinnati": (39.1031, -84.5120),
    "london": (51.5072, -0.1276),
    "manchester": (53.4808, -2.2426),
    "birmingham": (52.4862, -1.8904),
    "edinburgh": (55.9533, -3.1883),
    "bristol": (51.4545, -2.5879),
    "leeds": (53.8008, -1.5491),
    "dublin": (53.3498, -6.2603),
    "toronto": (43.6532, -79.3832),
    "vancouver": (49.2827, -123.1207),
    "calgary": (51.0447, -114.0719),
    "montreal": (45.5017, -73.5673),
    "ottawa": (45.4215, -75.6972),
    "sydney": (-33.8688, 151.2093),
    "melbourne": (-37.8136, 144.9631),
    "brisbane": (-27.4698, 153.0251),
    "perth": (-31.9505, 115.8605),
    "auckland": (-36.8509, 174.7645),
    "jacksonville": (30.3322, -81.6557),
    "fort worth": (32.7555, -97.3308),
    "memphis": (35.1495, -90.0490),
    "louisville": (38.2527, -85.7585),
    "baltimore": (39.2904, -76.6122),
    "milwaukee": (43.0389, -87.9065),
    "albuquerque": (35.0844, -106.6504),
    "tucson": (32.2226, -110.9747),
    "fresno": (36.7378, -119.7871),
    "omaha": (41.2565, -95.9345),
    "virginia beach": (36.8529, -75.9780),
    "oakland": (37.8044, -122.2712),
    "tulsa": (36.1540, -95.9928),
    "madison": (43.0731, -89.4012),
    "boise": (43.6150, -116.2023),
    "richmond": (37.5407, -77.4360),
    "des moines": (41.5868, -93.6250),
    "knoxville": (35.9606, -83.9207),
    "charleston": (32.7765, -79.9311),
    "savannah": (32.0809, -81.0912),
    "baton rouge": (30.4515, -91.1871),
    "wichita": (37.6872, -97.3301),
    "greenville": (34.8526, -82.3940),
    "lexington": (38.0406, -84.5037),
    "hartford": (41.7658, -72.6734),
    "providence": (41.8240, -71.4128),
    "buffalo": (42.8864, -78.8784),
    "rochester": (43.1566, -77.6088),
    "syracuse": (43.0481, -76.1474),
    "albany": (42.6526, -73.7562),
    "newark": (40.7357, -74.1724),
    "jersey city": (40.7178, -74.0431),
    "arlington": (38.8816, -77.0910),
    "bethesda": (38.9847, -77.0947),
    "annapolis": (38.9784, -76.4922),
    "durham": (35.9940, -78.8986),
    "asheville": (35.5951, -82.5515),
    "columbia": (34.0007, -81.0348),
    "chattanooga": (35.0456, -85.3097),
    "grand rapids": (42.9634, -85.6681),
    "ann arbor": (42.2808, -83.7430),
    "toledo": (41.6528, -83.5379),
    "dayton": (39.7589, -84.1916),
    "akron": (41.0814, -81.5190),
    "st. paul": (44.9537, -93.0900),
    "oklahoma city": (35.4676, -97.5164),
    "little rock": (34.7465, -92.2896),
    "el paso": (31.7619, -106.4850),
    "plano": (33.0198, -96.6989),
    "colorado springs": (38.8339, -104.8214),
    "reno": (39.5296, -119.8138),
    "spokane": (47.6588, -117.4260),
    "tacoma": (47.2529, -122.4443),
    "santa barbara": (34.4208, -119.6982),
    "pasadena": (34.1478, -118.1445),
    "irvine": (33.6846, -117.8265),
}

_CHAIN_HOSTS_SKIP = {
    "starbucks.com", "mcdonalds.com", "subway.com", "walmart.com", "target.com",
    "cvs.com", "walgreens.com", "chase.com", "bankofamerica.com", "wellsfargo.com",
    "citibank.com", "ups.com", "fedex.com", "usps.com", "dhl.com",
    "chipotle.com", "dunkindonuts.com", "dominos.com", "pizzahut.com",
    "allstate.com", "statefarm.com", "geico.com", "progressive.com",
    "edwardjones.com", "hrblock.com", "jacksonhewitt.com",
    "kellerwilliams.com", "kw.com", "remax.com", "coldwellbanker.com",
    "century21.com", "sothebysrealty.com", "compass.com", "berkshirehathaway.com",
    "regen.com", "regus.com", "wework.com", "servcorp.com",
}


async def _resolve_city_latlon(client: httpx.AsyncClient, city: str) -> Optional[Tuple[float, float]]:
    raw = (city or "").strip().lower()
    if not raw or raw in ("global", "remote", "worldwide", "united states", "us", "usa"):
        return None
    base = re.sub(r",.*$", "", raw).strip()
    if base in _OVERPASS_CITY_COORDS:
        return _OVERPASS_CITY_COORDS[base]
    try:
        resp = await client.get(
            f"https://nominatim.openstreetmap.org/search?q={quote(city)}&format=jsonv2&limit=1",
            timeout=8.0,
        )
        if resp.status_code == 200:
            rows = resp.json() or []
            if rows and rows[0].get("lat") and rows[0].get("lon"):
                return (float(rows[0]["lat"]), float(rows[0]["lon"]))
    except Exception:
        pass
    return None


async def search_overpass_businesses(
    city: str,
    limit: int = 120,
    niche: str = "",
    allow_global: bool = False,
) -> List[Dict[str, Any]]:
    """
    Fetch real independent local businesses with websites via OpenStreetMap Overpass API.
    Immune to search-engine CAPTCHAs/rate-limits; returns up to `limit` clean business sites.
    """
    cap = max(5, min(int(limit or 120), 1200))
    headers = {
        "User-Agent": "OutboundOS-LeadDiscovery/1.0",
        "Accept": "application/json",
    }
    results: List[Dict[str, Any]] = []
    seen_hosts = set()
    endpoints = (
        "https://overpass.kumi.systems/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass-api.de/api/interpreter",
    )

    try:
        async with httpx.AsyncClient(timeout=10.5, headers=headers) as client:
            coords = await _resolve_city_latlon(client, city)
            if not coords:
                return []
            lat, lon = coords
            ql = (
                f"[out:json][timeout:15];"
                f"("
                f'nwr["website"]["office"](around:18000,{lat:.4f},{lon:.4f});'
                f'nwr["website"]["amenity"~"^(dentist|doctors|clinic|veterinary|optometrist|chiropractor)$"](around:18000,{lat:.4f},{lon:.4f});'
                f'nwr["website"]["craft"](around:18000,{lat:.4f},{lon:.4f});'
                f");"
                f"out tags {cap * 2};"
            )
            elements = None
            for ep in endpoints:
                try:
                    resp = await client.post(ep, data={"data": ql})
                    if resp.status_code == 200 and resp.text.strip().startswith("{"):
                        elements = (resp.json() or {}).get("elements") or []
                        if elements:
                            break
                except Exception:
                    continue

            niche_toks = [t for t in re.findall(r"[a-z0-9]{3,}", (niche or "").lower()) if t not in {"and", "for", "the", "with", "ai", "consulting"}]
            for el in elements or []:
                tags = el.get("tags") or {}
                raw_name = (tags.get("name") or "").strip()
                website = sanitize_website_url(
                    tags.get("website") or tags.get("contact:website") or tags.get("url") or ""
                )
                if not raw_name or len(raw_name) < 2:
                    continue
                if website and not website.startswith(("http://", "https://")) and "." in website:
                    website = "https://" + website.lstrip("/")
                if not website.startswith(("http://", "https://")):
                    continue
                if is_poisoned_url(website, allow_global=allow_global):
                    continue
                host = urlparse(website).netloc.lower().removeprefix("www.")
                parts = [p for p in host.split(".") if p]
                root = ".".join(parts[-2:]) if len(parts) >= 2 else host
                if (
                    not host
                    or host in seen_hosts
                    or any(ex in host for ex in NON_BUSINESS_HOSTS)
                    or root in _CHAIN_HOSTS_SKIP
                ):
                    continue
                seen_hosts.add(host)
                category = tags.get("office") or tags.get("craft") or tags.get("amenity") or tags.get("shop") or "business"
                hay = f"{raw_name} {category} {tags.get('description', '')}".lower()
                if niche_toks and any(t in hay for t in niche_toks):
                    priority = 0
                elif tags.get("office") in ("consulting", "accountant", "lawyer", "architect", "financial", "it", "company", "insurance", "marketing"):
                    priority = 1
                else:
                    priority = 2
                phone = tags.get("phone") or tags.get("contact:phone") or ""
                results.append({
                    "company_name": raw_name,
                    "website": website,
                    "phone": phone,
                    "location": city,
                    "category": category,
                    "rating": 0.0,
                    "review_count": 0,
                    "source": "osm_overpass",
                    "_priority": priority,
                })
    except Exception:
        return []

    if results:
        results.sort(key=lambda r: r.pop("_priority", 2))
        return results[:cap]

    # Fast zero-rate-limit QLever OSM Planet fallback when Overpass mirrors throttle/timeout
    return await search_qlever_businesses(city=city, limit=cap, niche=niche, allow_global=allow_global)


async def search_qlever_businesses(
    city: str = "",
    limit: int = 120,
    niche: str = "",
    allow_global: bool = False,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """
    Query QLever OSM Planet SPARQL endpoint (~1-3s, no Overpass 429 rate-limit)
    for independent SMBs with real websites and city/country tags.
    """
    cap = max(5, min(int(limit or 120), 10000))
    city_base = re.sub(r",.*$", "", (city or "").strip()).strip()
    country_filter = (
        'FILTER(BOUND(?country) && ?country IN ("US","GB","CA","AU","IE","NZ"))'
        if allow_global
        else 'FILTER(BOUND(?country) && ?country = "US")'
    )
    city_clause = ""
    if city_base and city_base.lower() not in ("global", "remote", "worldwide", "united states", "us", "usa", "uk", "canada", "australia"):
        safe_city = re.sub(r'[^a-zA-Z0-9 .\-]', "", city_base)
        if safe_city:
            city_clause = f'FILTER(BOUND(?city) && LCASE(STR(?city)) = "{safe_city.lower()}")'

    off_clause = f"OFFSET {max(0, int(offset))} " if int(offset or 0) > 0 else ""
    ql_sparql = (
        'PREFIX osmkey: <https://www.openstreetmap.org/wiki/Key:> '
        'SELECT ?name ?website ?office ?city ?state ?country WHERE { '
        '?e osmkey:website ?website ; osmkey:name ?name ; osmkey:office ?office . '
        'OPTIONAL { ?e <https://www.openstreetmap.org/wiki/Key:addr:city> ?city } '
        'OPTIONAL { ?e <https://www.openstreetmap.org/wiki/Key:addr:state> ?state } '
        'OPTIONAL { ?e <https://www.openstreetmap.org/wiki/Key:addr:country> ?country } '
        'FILTER(?office IN ("lawyer","accountant","consulting","architect","financial","insurance","estate_agent","company","tax_advisor","it")) '
        f'{country_filter} {city_clause} '
        f'}} {off_clause}LIMIT {min(cap * 2, 12000)}'
    )
    results: List[Dict[str, Any]] = []
    seen_hosts = set()
    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers={"Accept": "application/sparql-results+json", "User-Agent": "OutboundOS-LeadDiscovery/1.0"},
        ) as client:
            resp = await client.post("https://qlever.dev/api/osm-planet", data={"query": ql_sparql})
            if resp.status_code != 200:
                return []
            bindings = ((resp.json() or {}).get("results") or {}).get("bindings") or []
            for row in bindings:
                raw_name = ((row.get("name") or {}).get("value") or "").strip()
                website = sanitize_website_url(((row.get("website") or {}).get("value") or "").strip())
                if website and not website.startswith(("http://", "https://")) and "." in website:
                    website = "https://" + website.lstrip("/")
                if not raw_name or len(raw_name) < 2 or not website.startswith(("http://", "https://")):
                    continue
                if is_poisoned_url(website, allow_global=allow_global):
                    continue
                host = urlparse(website).netloc.lower().removeprefix("www.")
                parts = [p for p in host.split(".") if p]
                root = ".".join(parts[-2:]) if len(parts) >= 2 else host
                if not host or host in seen_hosts or any(ex in host for ex in NON_BUSINESS_HOSTS) or root in _CHAIN_HOSTS_SKIP:
                    continue
                seen_hosts.add(host)
                c_city = ((row.get("city") or {}).get("value") or "").strip()
                c_state = ((row.get("state") or {}).get("value") or "").strip()
                c_cnt = ((row.get("country") or {}).get("value") or "US").strip().upper()
                if c_cnt == "US":
                    loc_str = f"{c_city}, {c_state}" if (c_city and c_state) else (c_city or c_state or city or "United States")
                elif c_cnt == "GB":
                    loc_str = f"{c_city or 'London'}, UK"
                elif c_cnt == "CA":
                    loc_str = f"{c_city or 'Toronto'}, Canada"
                elif c_cnt == "AU":
                    loc_str = f"{c_city or 'Sydney'}, Australia"
                elif c_cnt == "IE":
                    loc_str = f"{c_city or 'Dublin'}, Ireland"
                elif c_cnt == "NZ":
                    loc_str = f"{c_city or 'Auckland'}, New Zealand"
                else:
                    loc_str = city or c_city or c_cnt
                results.append({
                    "company_name": raw_name,
                    "website": website,
                    "phone": "",
                    "location": loc_str,
                    "category": ((row.get("office") or {}).get("value") or "business").strip(),
                    "rating": 0.0,
                    "review_count": 0,
                    "source": "osm_qlever",
                })
                if len(results) >= cap:
                    break
    except Exception:
        return []
    return results

def _generate_seed_leads(niche: str, location: str, count: int) -> List[Dict[str, Any]]:
    """Deprecated synthetic placeholder generator disabled to guarantee real verified domains only."""
    return []
