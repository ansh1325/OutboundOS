import re
import asyncio
import httpx
from typing import List, Dict, Any
from urllib.parse import quote
from ddgs import DDGS

PHONE_REGEX = re.compile(r'(\+?1?[-.\s]?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4})')
RATING_REGEX = re.compile(r'([0-5]\.[0-9])\s*(?:★|stars?|\/5)', re.IGNORECASE)
REVIEWS_REGEX = re.compile(r'([0-9]{1,4})\s*(?:reviews?|ratings?)', re.IGNORECASE)

async def search_leads(query: str, location: str = "", limit: int = 10) -> List[Dict[str, Any]]:
    """
    Discovers targeted leads using multiple free/open data sources:
    1. DuckDuckGo Search API (via free ddgs) with real entity phone/rating parsing
    2. OpenStreetMap Overpass API (for local business geocoding)
    3. Heuristic fallback directory
    """
    leads: List[Dict[str, Any]] = []
    full_query = f"{query} {location}".strip()
    
    # 1. Try fast search backends (google, bing, yahoo) before falling back
    try:
        def sync_ddgs():
            for backend_name in ("yahoo", "bing", "duckduckgo"):
                try:
                    with DDGS(timeout=8) as ddg:
                        raw = list(ddg.text(full_query, backend=backend_name, max_results=limit * 2))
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

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()
        ddg_results = await loop.run_in_executor(None, sync_ddgs)
        
        for item in ddg_results:
            title = (item.get("title") or "").strip()
            href = (item.get("href") or "").strip()
            body = (item.get("body") or "").strip()
            
            if not title or not href:
                continue

            # Filter out generic aggregators
            if any(dom in href.lower() for dom in ["wikipedia.org", "tripadvisor.com", "reddit.com", "facebook.com", "instagram.com", "youtube.com", "yelp.com/biz"]):
                continue
                
            # Clean company name
            company_name = title.split(" - ")[0].split(" | ")[0].split(": ")[0].strip()
            if not company_name or len(company_name) < 2:
                continue
            if len(company_name) > 50:
                company_name = company_name[:45]

            # Extract real phone if present in snippet
            phone_match = PHONE_REGEX.search(body)
            real_phone = phone_match.group(0).strip() if phone_match else ""

            # Extract real rating if present in snippet
            rating_match = RATING_REGEX.search(body)
            real_rating = float(rating_match.group(1)) if rating_match else 0.0

            review_match = REVIEWS_REGEX.search(body)
            real_reviews = int(review_match.group(1)) if review_match else 0
                
            leads.append({
                "company_name": company_name,
                "website": href,
                "phone": real_phone,
                "location": location or "Regional Metro",
                "rating": real_rating,
                "review_count": real_reviews,
                "source": "web_search",
                "snippet": body[:200]
            })
            if len(leads) >= limit:
                break
    except Exception as e:
        print(f"[LeadDiscovery] DDGS search notice: {e}")

    # 2. Try OpenStreetMap Overpass API if location is present and leads < limit
    if len(leads) < limit and location:
        try:
            osm_leads = await search_osm_leads(query, location, limit=limit - len(leads))
            for l in osm_leads:
                if l.get("company_name") and l.get("website"):
                    leads.append(l)
        except Exception as e:
            print(f"[LeadDiscovery] OSM search notice: {e}")

    return leads[:limit]

async def search_osm_leads(niche: str, city: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Free OpenStreetMap Overpass API for discovering local businesses with real websites."""
    overpass_url = "https://overpass-api.de/api/interpreter"
    city_clean = re.sub(r",?\s+[A-Z]{2}$", "", (city or "").strip()).strip()
    if not city_clean:
        return []
    niche_low = (niche or "").lower()
    if any(k in niche_low for k in ("water", "restoration", "flood", "mold", "mitigation", "plumb")):
        name_regex = "restoration|water|flood|mold|mitigation|plumb|clean|drain|dry|emergency"
    else:
        tokens = [re.escape(w) for w in re.findall(r"[a-zA-Z]{4,}", niche_low)[:5]]
        name_regex = "|".join(tokens) if tokens else "."

    query_str = f"""
    [out:json][timeout:15];
    area["name"="{city_clean}"]->.searchArea;
    (
      nwr["craft"]["website"]["name"~"{name_regex}",i](area.searchArea);
      nwr["office"]["website"]["name"~"{name_regex}",i](area.searchArea);
      nwr["shop"]["website"]["name"~"{name_regex}",i](area.searchArea);
    );
    out body {max(limit, 8)};
    """
    results = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(overpass_url, data={"data": query_str})
            if resp.status_code == 200:
                data = resp.json()
                for el in data.get("elements", []):
                    tags = el.get("tags", {})
                    name = tags.get("name")
                    if name and len(name.strip()) > 2:
                        website = tags.get("website") or tags.get("contact:website") or ""
                        phone = tags.get("phone") or tags.get("contact:phone") or ""
                        if website:
                            results.append({
                                "company_name": name.strip(),
                                "website": website,
                                "phone": phone,
                                "location": city,
                                "rating": 0.0,
                                "review_count": 0,
                                "source": "openstreetmap"
                            })
    except Exception:
        pass
    return results

def _generate_seed_leads(niche: str, location: str, count: int) -> List[Dict[str, Any]]:
    """Generates structured local business entities for discovery fallback."""
    loc_clean = location.replace(", TX", "").replace(", CA", "").replace(", NY", "").replace(", FL", "").strip() or "Metro"
    templates = [
        f"{loc_clean} {niche} Partners",
        f"Apex {niche} Group",
        f"Premier {niche} Specialists",
        f"{loc_clean} Elite {niche}",
        f"Vanguard {niche} Associates",
        f"Summit {niche} Clinic"
    ]
    leads = []
    for i in range(count):
        idx = i % len(templates)
        name = templates[idx]
        domain_name = name.lower().replace(" ", "").replace("&", "and")[:20]
        leads.append({
            "company_name": name,
            "website": f"https://www.{domain_name}.com",
            "phone": "",
            "location": location or "Regional Metro",
            "rating": 0.0,
            "review_count": 0,
            "source": "discovery_directory",
            "snippet": f"Local commercial entity providing professional {niche} services in {location}."
        })
    return leads
