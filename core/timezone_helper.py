import json
import re
import time as _time
import zoneinfo
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# Mapping of US states to IANA timezones
STATE_TO_TZ = {
    # Eastern Time (America/New_York)
    "CT": "America/New_York", "DE": "America/New_York", "FL": "America/New_York", "GA": "America/New_York",
    "IN": "America/Indiana/Indianapolis", "KY": "America/New_York", "ME": "America/New_York", "MD": "America/New_York",
    "MA": "America/New_York", "MI": "America/Detroit", "NH": "America/New_York", "NJ": "America/New_York",
    "NY": "America/New_York", "NC": "America/New_York", "OH": "America/New_York", "PA": "America/New_York",
    "RI": "America/New_York", "SC": "America/New_York", "VT": "America/New_York", "VA": "America/New_York",
    "WV": "America/New_York", "DC": "America/New_York",

    # Central Time (America/Chicago)
    "AL": "America/Chicago", "AR": "America/Chicago", "IL": "America/Chicago", "IA": "America/Chicago",
    "KS": "America/Chicago", "LA": "America/Chicago", "MN": "America/Chicago", "MS": "America/Chicago",
    "MO": "America/Chicago", "NE": "America/Chicago", "ND": "America/Chicago", "OK": "America/Chicago",
    "SD": "America/Chicago", "TN": "America/Chicago", "TX": "America/Chicago", "WI": "America/Chicago",

    # Mountain Time (America/Denver)
    "CO": "America/Denver", "ID": "America/Denver", "MT": "America/Denver", "NM": "America/Denver",
    "UT": "America/Denver", "WY": "America/Denver", "AZ": "America/Phoenix",

    # Pacific / Alaska / Hawaii Time
    "CA": "America/Los_Angeles", "NV": "America/Los_Angeles", "OR": "America/Los_Angeles", "WA": "America/Los_Angeles",
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
}

# Major international cities / regions mapping
CITY_COUNTRY_TO_TZ = {
    "london": "Europe/London",
    "uk": "Europe/London",
    "united kingdom": "Europe/London",
    "england": "Europe/London",
    "manchester": "Europe/London",
    "birmingham": "Europe/London",
    "toronto": "America/Toronto",
    "vancouver": "America/Vancouver",
    "montreal": "America/Toronto",
    "canada": "America/Toronto",
    "sydney": "Australia/Sydney",
    "melbourne": "Australia/Melbourne",
    "brisbane": "Australia/Brisbane",
    "australia": "Australia/Sydney",
    "dublin": "Europe/Dublin",
    "ireland": "Europe/Dublin",
    "berlin": "Europe/Berlin",
    "germany": "Europe/Berlin",
    "paris": "Europe/Paris",
    "france": "Europe/Paris",
    "amsterdam": "Europe/Amsterdam",
    "singapore": "Asia/Singapore",
    "dubai": "Asia/Dubai",
    "uae": "Asia/Dubai"
}

US_CITY_TO_TZ = {
    "austin": "America/Chicago",
    "dallas": "America/Chicago",
    "houston": "America/Chicago",
    "san antonio": "America/Chicago",
    "fort worth": "America/Chicago",
    "chicago": "America/Chicago",
    "nashville": "America/Chicago",
    "memphis": "America/Chicago",
    "new orleans": "America/Chicago",
    "kansas city": "America/Chicago",
    "minneapolis": "America/Chicago",
    "st. louis": "America/Chicago",
    "st louis": "America/Chicago",
    "oklahoma city": "America/Chicago",
    "tulsa": "America/Chicago",
    "omaha": "America/Chicago",
    "indianapolis": "America/Indiana/Indianapolis",
    "louisville": "America/New_York",
    "phoenix": "America/Phoenix",
    "tucson": "America/Phoenix",
    "scottsdale": "America/Phoenix",
    "mesa": "America/Phoenix",
    "denver": "America/Denver",
    "colorado springs": "America/Denver",
    "salt lake city": "America/Denver",
    "albuquerque": "America/Denver",
    "boise": "America/Denver",
    "los angeles": "America/Los_Angeles",
    "san diego": "America/Los_Angeles",
    "san francisco": "America/Los_Angeles",
    "san jose": "America/Los_Angeles",
    "sacramento": "America/Los_Angeles",
    "fresno": "America/Los_Angeles",
    "seattle": "America/Los_Angeles",
    "tacoma": "America/Los_Angeles",
    "spokane": "America/Los_Angeles",
    "portland": "America/Los_Angeles",
    "las vegas": "America/Los_Angeles",
    "reno": "America/Los_Angeles",
    "miami": "America/New_York",
    "orlando": "America/New_York",
    "tampa": "America/New_York",
    "jacksonville": "America/New_York",
    "atlanta": "America/New_York",
    "charlotte": "America/New_York",
    "raleigh": "America/New_York",
    "new york": "America/New_York",
    "nyc": "America/New_York",
    "boston": "America/New_York",
    "philadelphia": "America/New_York",
    "pittsburgh": "America/New_York",
    "baltimore": "America/New_York",
    "richmond": "America/New_York",
    "virginia beach": "America/New_York",
    "detroit": "America/Detroit",
    "columbus": "America/New_York",
    "cleveland": "America/New_York",
    "cincinnati": "America/New_York",
    "toledo": "America/New_York",
    "akron": "America/New_York",
    "dayton": "America/New_York",
    "charleston": "America/New_York",
    "columbia": "America/New_York",
    "greenville": "America/New_York",
    "savannah": "America/New_York",
    "norfolk": "America/New_York",
    "naples": "America/New_York",
    "sarasota": "America/New_York",
    "pensacola": "America/Chicago",
    "huntsville": "America/Chicago",
    "birmingham": "America/Chicago",
    "little rock": "America/Chicago",
    "baton rouge": "America/Chicago",
    "wichita": "America/Chicago",
    "des moines": "America/Chicago",
    "milwaukee": "America/Chicago",
    "madison": "America/Chicago",
    "el paso": "America/Denver",
    "knoxville": "America/New_York",
    "chattanooga": "America/New_York",
    "lexington": "America/New_York",
    "durham": "America/New_York",
    "greensboro": "America/New_York",
    "honolulu": "Pacific/Honolulu",
    "anchorage": "America/Anchorage",
}

def resolve_prospect_timezone(location: str) -> str:
    """
    Resolves any prospect location (e.g. 'Dallas, TX', 'Miami, FL', 'London, UK', 'Plumber in Seattle')
    to an exact IANA timezone string. Defaults to America/New_York (US Eastern standard).
    """
    if not location:
        return "America/New_York"

    clean_loc = location.strip().lower()

    # 1. Explicit comma + 2-letter US state code ('Birmingham, AL') takes top priority
    comma_state = re.search(r',\s*([A-Za-z]{2})\b', location)
    if comma_state:
        sc = comma_state.group(1).upper()
        if sc in STATE_TO_TZ:
            return STATE_TO_TZ[sc]

    # 2. Full US state names with word boundaries
    state_names = {
        "texas": "America/Chicago", "california": "America/Los_Angeles", "florida": "America/New_York",
        "new york": "America/New_York", "illinois": "America/Chicago", "georgia": "America/New_York",
        "north carolina": "America/New_York", "south carolina": "America/New_York",
        "pennsylvania": "America/New_York", "ohio": "America/New_York", "tennessee": "America/Chicago",
        "alabama": "America/Chicago", "louisiana": "America/Chicago", "kentucky": "America/New_York",
        "michigan": "America/Detroit", "arizona": "America/Phoenix", "colorado": "America/Denver",
        "washington": "America/Los_Angeles", "massachusetts": "America/New_York", "virginia": "America/New_York",
        "oregon": "America/Los_Angeles", "nevada": "America/Los_Angeles", "indiana": "America/Indiana/Indianapolis",
        "alaska": "America/Anchorage", "hawaii": "Pacific/Honolulu",
    }
    for name, tz in state_names.items():
        if re.search(r'\b' + re.escape(name) + r'\b', clean_loc):
            return tz

    # 3. International cities/countries
    for key, tz in CITY_COUNTRY_TO_TZ.items():
        if re.search(r'\b' + re.escape(key) + r'\b', clean_loc):
            return tz

    # 4. Mapped US cities (evaluated BEFORE bare 2-letter uppercase tokens so 'LA' / 'Austin TX' never misroutes)
    for city, tz in US_CITY_TO_TZ.items():
        if re.search(r'\b' + re.escape(city) + r'\b', clean_loc):
            return tz

    # 5. Standalone uppercase 2-letter US state code (e.g., 'Austin TX'), ignoring 'LA' ambiguity unless trailing
    bare_state = re.search(r'\b([A-Z]{2})\b', location)
    if bare_state:
        sc = bare_state.group(1).upper()
        if sc in STATE_TO_TZ and (sc != "LA" or "los angeles" not in clean_loc):
            return STATE_TO_TZ[sc]

    return "America/New_York"

def get_prospect_local_time(location: str) -> Tuple[datetime, str]:
    """Returns the prospect's current local datetime and timezone name."""
    tz_str = resolve_prospect_timezone(location)
    try:
        tz = zoneinfo.ZoneInfo(tz_str)
    except Exception:
        tz = zoneinfo.ZoneInfo("America/New_York")
        tz_str = "America/New_York"
        
    prospect_now = datetime.now(tz)
    return prospect_now, tz_str

INDUSTRY_PEAK_WINDOWS = {
    # 1. Healthcare, Dental & Clinical:
    # Before morning patient block (7:30-9:15 AM), lunch break (12:00-1:30 PM), post-clinic desk hours (5:00-7:30 PM)
    "dental": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "dentist": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "orthodont": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "medical": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "doctor": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "clinic": [(7.5, 9.25), (12.0, 13.5), (17.0, 19.5)],
    "chiropract": [(7.5, 9.0), (12.0, 13.5), (17.0, 19.0)],
    "physical therapy": [(7.5, 9.0), (12.0, 13.5), (17.0, 19.0)],
    "physio": [(7.5, 9.0), (12.0, 13.5), (17.0, 19.0)],
    "medspa": [(8.5, 10.0), (12.5, 14.0), (17.0, 19.0)],
    "dermatol": [(8.0, 9.5), (12.0, 13.5), (17.0, 19.0)],
    "vet": [(7.0, 8.5), (12.5, 14.0), (17.5, 19.5)],
    "optometr": [(8.0, 9.5), (12.5, 14.0), (17.0, 19.0)],

    # 2. Blue-Collar & Home Services (aligned with real field-trade reply peaks):
    # Morning office prep before field dispatch (7:30-9:30 AM), midday lunch desk check (12:00-1:45 PM),
    # and end-of-day invoicing wrap-up (4:30-6:45 PM)
    "water damage": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "restoration": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "mitigation": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "remediation": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "roofing": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "roofer": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "hvac": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "plumbing": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "plumber": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "electric": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "contractor": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "landscap": [(7.0, 9.0), (12.0, 13.5), (16.5, 18.75)],
    "paint": [(7.5, 9.5), (12.0, 13.75), (16.5, 18.75)],
    "pest": [(7.5, 9.25), (12.0, 13.5), (16.5, 18.75)],
    "solar": [(7.5, 9.25), (12.5, 14.0), (16.5, 19.0)],
    "pool": [(7.5, 9.25), (12.0, 13.5), (16.5, 18.75)],
    "construction": [(7.5, 9.25), (12.0, 13.5), (16.5, 18.75)],

    # 3. Real Estate & Property Management:
    # Morning desk block (8:30-10:00 AM), between afternoon showings (1:00-2:30 PM), evening contract review (6:00-7:45 PM)
    "real estate": [(8.5, 10.0), (13.0, 14.5), (18.0, 19.75)],
    "realtor": [(8.5, 10.0), (13.0, 14.5), (18.0, 19.75)],
    "broker": [(8.5, 10.0), (13.0, 14.5), (18.0, 19.75)],
    "property manage": [(8.5, 10.5), (13.5, 15.5)],

    # 4. SaaS, Technology & Startups:
    # After morning Slack/standups (9:30-11:30 AM) and afternoon focus block (14:00-16:30 PM)
    "saas": [(9.5, 11.5), (14.0, 16.5)],
    "software": [(9.5, 11.5), (14.0, 16.5)],
    "tech": [(9.5, 11.5), (14.0, 16.5)],
    "startup": [(9.5, 11.5), (14.0, 16.5)],
    "ai": [(9.5, 11.5), (14.0, 16.5)],

    # 5. Legal & Professional:
    # Before morning court/hearings (8:00-9:45 AM) and after court adjournment/memos (16:30-18:30 PM)
    "law": [(8.0, 9.75), (13.5, 15.0), (16.5, 18.5)],
    "legal": [(8.0, 9.75), (13.5, 15.0), (16.5, 18.5)],
    "attorney": [(8.0, 9.75), (13.5, 15.0), (16.5, 18.5)],
    "lawyer": [(8.0, 9.75), (13.5, 15.0), (16.5, 18.5)],

    # 6. Finance, Accounting & Insurance:
    # Early morning briefing (8:00-9:30 AM) & post-market close (16:00-17:45 PM)
    "cpa": [(8.0, 9.5), (16.0, 17.75)],
    "account": [(8.0, 9.5), (16.0, 17.75)],
    "bookkeep": [(8.5, 10.5), (14.0, 16.0)],
    "tax": [(8.0, 9.5), (16.0, 17.75)],
    "wealth": [(7.75, 9.25), (16.25, 17.75)],
    "financial": [(8.0, 9.5), (16.0, 17.75)],
    "insurance": [(8.5, 10.5), (13.5, 15.5)],

    # 7. Hospitality, Restaurants & Bars:
    # Strictly afternoon lull between lunch & dinner service (14:00-16:45 PM). NEVER lunch rush (11:30-14:00) or dinner service (17:00+)
    "restaurant": [(14.0, 16.75)],
    "bar": [(14.0, 16.75)],
    "cafe": [(14.0, 16.75)],
    "bakery": [(13.5, 16.0)],
    "cater": [(14.0, 16.75)],
    "hospitality": [(9.0, 11.0), (14.0, 16.5)],
    "hotel": [(9.0, 11.0), (14.0, 16.5)],

    # 8. Fitness, Gyms & Studios:
    # Between early morning training rush and evening crowd (6:30-8:00 AM & 13:30-15:45 PM)
    "gym": [(6.5, 8.0), (13.5, 15.75)],
    "fitness": [(6.5, 8.0), (13.5, 15.75)],
    "crossfit": [(6.5, 8.0), (13.5, 15.75)],
    "yoga": [(7.0, 8.5), (13.5, 15.75)],
    "trainer": [(6.5, 8.0), (13.5, 15.75)],
    "pilates": [(7.0, 8.5), (13.5, 15.75)],

    # 9. Automotive:
    # Before bays open (7:00-8:30 AM) & closing out tickets (16:30-18:30 PM)
    "auto repair": [(7.0, 8.5), (16.5, 18.5)],
    "mechanic": [(7.0, 8.5), (16.5, 18.5)],
    "body shop": [(7.0, 8.5), (16.5, 18.5)],
    "dealership": [(9.0, 10.5), (15.0, 17.0)],
    "towing": [(7.0, 8.5), (16.5, 18.5)],

    # 10. Logistics, Freight & Trucking:
    # Dispatch cycles (6:30-8:00 AM & 12:30-14:00 PM & 16:30-18:00 PM)
    "logistics": [(6.5, 8.0), (12.5, 14.0), (16.5, 18.0)],
    "freight": [(6.5, 8.0), (12.5, 14.0), (16.5, 18.0)],
    "trucking": [(6.5, 8.0), (12.5, 14.0), (16.5, 18.0)],

    # 11. Commercial Cleaning & Janitorial:
    # Mid-day management block before evening crew shifts (9:00-11:30 AM & 14:00-16:00 PM)
    "cleaning": [(9.0, 11.5), (14.0, 16.0)],
    "janitor": [(9.0, 11.5), (14.0, 16.0)],

    # 12. E-Commerce & Retail:
    # Morning order review (10:00-12:00 PM) & afternoon strategy (15:00-17:00 PM)
    "ecommerce": [(10.0, 12.0), (15.0, 17.0)],
    "e-commerce": [(10.0, 12.0), (15.0, 17.0)],
    "retail": [(10.0, 12.0), (15.0, 17.0)],

    # 13. Architecture & Engineering:
    # Project design & site review blocks (8:30-10:30 AM & 15:30-17:30 PM)
    "architect": [(8.5, 10.5), (15.5, 17.5)],
    "engineering": [(8.5, 10.5), (15.5, 17.5)],
}

def detect_industry_hint(text: str) -> Optional[str]:
    """Scans text (ICP description, campaign name, company name) for known industry keywords."""
    if not text:
        return None
    lower_text = text.lower()
    # Sort keys by length descending so multi-word keys ("real estate", "auto repair") match before single words
    sorted_keys = sorted(INDUSTRY_PEAK_WINDOWS.keys(), key=len, reverse=True)
    for key in sorted_keys:
        if re.search(r'\b' + re.escape(key) + r'\b', lower_text):
            return key
    return None

_LEARNED_WINDOWS_CACHE: Dict[Optional[int], Tuple[float, List[Tuple[float, float]]]] = {}


def _merge_windows(windows: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    clean: List[Tuple[float, float]] = []
    for s, e in windows:
        try:
            sf, ef = round(max(6.0, float(s)), 2), round(min(20.5, float(e)), 2)
        except Exception:
            continue
        if ef > sf:
            clean.append((sf, ef))
    if not clean:
        return []
    clean.sort(key=lambda w: w[0])
    merged = [clean[0]]
    for sf, ef in clean[1:]:
        ls, le = merged[-1]
        if sf <= le + 0.15:
            merged[-1] = (ls, max(le, ef))
        else:
            merged.append((sf, ef))
    return merged


def _parse_window_item(item: Any) -> Optional[Tuple[float, float]]:
    if isinstance(item, (list, tuple)) and len(item) == 2:
        try:
            return float(item[0]), float(item[1])
        except Exception:
            return None
    if isinstance(item, str):
        m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?\s*$", item)
        if m:
            sh = int(m.group(1)) + (int(m.group(2) or 0) / 60.0)
            eh = int(m.group(3)) + (int(m.group(4) or 0) / 60.0)
            return sh, eh
    return None


def parse_custom_send_windows(strategy_json: Optional[str]) -> List[Tuple[float, float]]:
    """Extracts explicit audience-specific send windows from a campaign's strategy_json."""
    if not strategy_json:
        return []
    try:
        obj = json.loads(strategy_json) if isinstance(strategy_json, str) else strategy_json
    except Exception:
        return []
    if not isinstance(obj, dict):
        return []
    raw = obj.get("optimal_send_windows") or obj.get("send_windows") or []
    parsed: List[Tuple[float, float]] = []
    for entry in raw:
        w = _parse_window_item(entry)
        if w:
            parsed.append(w)
    return _merge_windows(parsed)


def learn_campaign_reply_windows(campaign_id: Optional[int] = None, min_replies: int = 4) -> List[Tuple[float, float]]:
    """
    Learns empirical best-reply local hour windows from actual prospect replies for this audience/campaign
    (cached 15 minutes per campaign_id).
    """
    now_mono = _time.monotonic()
    cached = _LEARNED_WINDOWS_CACHE.get(campaign_id)
    if cached and (now_mono - cached[0]) < 900.0:
        return list(cached[1])

    from database import get_connection
    hour_weights: Dict[int, float] = {}
    total_weight = 0.0
    conn = None
    try:
        conn = get_connection()
        if campaign_id is not None:
            rows = conn.execute(
                """
                SELECT DISTINCT pm.id, pm.detected_intent, pm.processed_at, pm.subject, l.location
                FROM processed_inbox_messages pm
                JOIN leads l ON (
                    LOWER(TRIM(l.email)) = LOWER(TRIM(pm.sender_email))
                    OR (
                        INSTR(pm.sender_email, '@') > 0 AND INSTR(l.email, '@') > 0
                        AND LOWER(SUBSTR(l.email, INSTR(l.email, '@') + 1)) = LOWER(SUBSTR(pm.sender_email, INSTR(pm.sender_email, '@') + 1))
                        AND LOWER(SUBSTR(l.email, INSTR(l.email, '@') + 1)) NOT IN ('gmail.com','yahoo.com','hotmail.com','outlook.com','aol.com','icloud.com')
                    )
                    OR EXISTS (
                        SELECT 1 FROM outreach o_sub
                        WHERE o_sub.lead_id = l.id
                          AND o_sub.status = 'replied'
                          AND COALESCE(o_sub.account_id, l.assigned_account_id) = pm.account_id
                          AND (
                              LOWER(TRIM(COALESCE(o_sub.message_id, ''))) = LOWER(TRIM(COALESCE(pm.message_id, '')))
                              OR (
                                  COALESCE(pm.subject, '') != ''
                                  AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o_sub.subject, ''), 'Re: ', ''), 're: ', ''))) =
                                      LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject, ''), 'Re: ', ''), 're: ', '')))
                              )
                          )
                    )
                )
                WHERE l.campaign_id = ?
                  AND COALESCE(pm.detected_intent, '') NOT IN ('WARMUP_PEER', 'BOUNCE', 'DEFERRED', 'HUMAN_GMAIL_SENT', 'OUT_OF_OFFICE', 'UNSUBSCRIBE', 'WRONG_PERSON', 'POLITE_DECLINE', 'OBJECTION')
                """,
                (campaign_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT pm.detected_intent, pm.processed_at, pm.subject, COALESCE(l.location, '') AS location
                FROM processed_inbox_messages pm
                LEFT JOIN leads l ON LOWER(TRIM(l.email)) = LOWER(TRIM(pm.sender_email))
                WHERE COALESCE(pm.detected_intent, '') NOT IN ('WARMUP_PEER', 'BOUNCE', 'DEFERRED', 'HUMAN_GMAIL_SENT', 'OUT_OF_OFFICE', 'UNSUBSCRIBE', 'WRONG_PERSON', 'POLITE_DECLINE', 'OBJECTION')
                """,
            ).fetchall()

        intent_weights = {
            "MEETING_READY": 2.0,
            "NEEDS_HUMAN_REVIEW": 2.0,
            "HUMAN_HANDOFF": 1.8,
            "CALENDLY_BOOKED": 2.0,
            "QUESTION": 1.6,
            "ACKNOWLEDGEMENT": 1.0,
        }
        seen_keys = set()
        for r in rows:
            ts = r["processed_at"]
            loc = (r["location"] or "").strip()
            if not loc and r["subject"]:
                s_clean = re.sub(r"^(?:re|fwd?)\s*:\s*", "", str(r["subject"]).strip(), flags=re.IGNORECASE)
                if s_clean:
                    m_loc = conn.execute(
                        "SELECT l2.location FROM outreach o2 JOIN leads l2 ON l2.id = o2.lead_id WHERE LOWER(o2.subject) LIKE ? LIMIT 1",
                        (f"%{s_clean.lower()}%",),
                    ).fetchone()
                    if m_loc:
                        loc = (m_loc["location"] or "").strip()
            if not ts:
                continue
            ded = (ts, r["subject"], loc)
            if ded in seen_keys:
                continue
            seen_keys.add(ded)
            try:
                utc_dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                if utc_dt.tzinfo is None:
                    utc_dt = utc_dt.replace(tzinfo=timezone.utc)
                tz_str = resolve_prospect_timezone(loc)
                loc_dt = utc_dt.astimezone(zoneinfo.ZoneInfo(tz_str))
            except Exception:
                continue
            hr = loc_dt.hour
            if hr < 7 or hr > 19:
                continue
            w = intent_weights.get(str(r["detected_intent"] or "").upper(), 0.8)
            hour_weights[hr] = hour_weights.get(hr, 0.0) + w
            total_weight += w
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()

    learned: List[Tuple[float, float]] = []
    if total_weight >= float(min_replies):
        top_hours = [h for h, w in sorted(hour_weights.items(), key=lambda kv: kv[1], reverse=True) if w >= total_weight * 0.16][:3]
        learned = _merge_windows([(max(7.5, h - 0.5), min(19.0, h + 1.25)) for h in top_hours])

    _LEARNED_WINDOWS_CACHE[campaign_id] = (now_mono, learned)
    return list(learned)


def resolve_audience_windows(
    industry: Optional[str] = None,
    campaign_id: Optional[int] = None,
    strategy_json: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolves custom + empirically learned + industry-specific peak reply windows."""
    custom_wins = parse_custom_send_windows(strategy_json)
    learned_wins = learn_campaign_reply_windows(campaign_id)
    matched_key = detect_industry_hint(industry or "")
    industry_wins = list(INDUSTRY_PEAK_WINDOWS[matched_key]) if matched_key else []

    if custom_wins:
        windows = _merge_windows(custom_wins + learned_wins)
        source = "custom+learned" if learned_wins else "custom"
    elif industry_wins and learned_wins:
        windows = _merge_windows(industry_wins + learned_wins)
        source = "learned+industry"
    elif industry_wins:
        windows = _merge_windows(industry_wins)
        source = "industry"
    elif learned_wins:
        windows = list(learned_wins)
        source = "learned"
    else:
        windows = [(8.5, 11.25), (13.5, 16.25)]
        source = "default"

    return {
        "windows": windows,
        "source": source,
        "industry_key": matched_key or "general",
        "learned_windows": learned_wins,
    }


def evaluate_prospect_send_timing(
    location: str,
    allow_sundays: Optional[bool] = None,
    industry: Optional[str] = None,
    campaign_id: Optional[int] = None,
    strategy_json: Optional[str] = None,
    strict_peak: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates prospect local time against audience-custom & learned peak reply windows.
    tier=2: Inside audience's Peak Reply Window right now.
    tier=1: Inside general safe daytime hours fallback (allowed unless strict_peak=True).
    tier=0: Outside safe sending hours -> hold.
    """
    from config import settings
    if allow_sundays is None:
        if strategy_json is not None or campaign_id is not None:
            try:
                from core.campaign_profile import resolve_campaign_profile
                prof = resolve_campaign_profile(
                    campaign_id=campaign_id,
                    icp=industry or "",
                    strategy_json=strategy_json,
                )
                allow_sundays = bool(prof.get("allow_sundays"))
            except Exception:
                allow_sundays = getattr(settings, "SEND_ON_SUNDAYS", True)
        else:
            allow_sundays = getattr(settings, "SEND_ON_SUNDAYS", True)

    prospect_now, tz_name = get_prospect_local_time(location)
    hour_decimal = prospect_now.hour + (prospect_now.minute / 60.0)
    time_str = prospect_now.strftime("%I:%M %p %Z")
    aud = resolve_audience_windows(industry=industry, campaign_id=campaign_id, strategy_json=strategy_json)
    windows = aud["windows"]
    matched_key = aud["industry_key"]

    if prospect_now.weekday() == 6:
        if not allow_sundays:
            return {
                "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
                "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
                "reason": f"Sunday in {tz_name} ({time_str}) - Sunday sending disabled",
            }
        ind_lower = (industry or "").lower()
        is_emergency = any(k in ind_lower for k in ("water damage", "restoration", "mitigation", "remediation", "emergency", "plumb", "flood"))
        min_sunday_hour = 8.5 if is_emergency else 10.0
        if min_sunday_hour <= hour_decimal <= 19.5:
            is_peak_sun = (8.5 <= hour_decimal <= 11.75) or (17.0 <= hour_decimal <= 19.25)
            return {
                "allowed": True, "is_peak": is_peak_sun, "tier": 2 if is_peak_sun else 1, "hour_decimal": hour_decimal,
                "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
                "reason": f"Sunday {time_str} in {tz_name} (Active Sunday outreach window for {'emergency trade' if is_emergency else 'general B2B'})",
            }
        return {
            "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
            "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
            "reason": f"Sunday {time_str} in {tz_name} (Outside Sunday {min_sunday_hour:.1f}h - 7:30pm window, holds safely)",
        }

    in_peak = any(start <= hour_decimal <= end for start, end in windows)
    upcoming = [int(round((start - hour_decimal) * 60.0)) for start, _ in windows if start > hour_decimal]
    mins_to_next = min(upcoming) if upcoming else None

    if in_peak:
        return {
            "allowed": True,
            "is_peak": True,
            "tier": 2,
            "hour_decimal": hour_decimal,
            "minutes_to_next_peak": 0,
            "windows": windows,
            "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Peak reply window [{aud['source']}: {matched_key}])",
        }

    if matched_key in ("restaurant", "bar", "cafe", "cater", "bakery"):
        return {
            "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
            "minutes_to_next_peak": mins_to_next, "windows": windows, "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Holding: Service rush for {matched_key})",
        }

    if (not strict_peak) and (8.5 <= hour_decimal <= 17.5):
        return {
            "allowed": True,
            "is_peak": False,
            "tier": 1,
            "hour_decimal": hour_decimal,
            "minutes_to_next_peak": mins_to_next,
            "windows": windows,
            "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Standard daytime window for {matched_key})",
        }

    return {
        "allowed": False,
        "is_peak": False,
        "tier": 0,
        "hour_decimal": hour_decimal,
        "minutes_to_next_peak": mins_to_next,
        "windows": windows,
        "source": aud["source"],
        "reason": f"{time_str} in {tz_name} (Outside business hours for {matched_key}, holding safely)",
    }


def should_hold_for_audience_peak(
    timing: Dict[str, Any],
    has_peak_peers: bool = False,
    allow_late_catchup: bool = False,
) -> Tuple[bool, str]:
    """
    Decides whether an off-peak (tier=1) lead should wait cleanly for a higher-reply audience peak window:
    - Peak (tier=2) leads ALWAYS dispatch immediately.
    - If peak leads exist elsewhere in the US right now, hold off-peak leads so they don't consume peak quota.
    - If another peak window for THIS lead opens within 120 mins (and not in late-day catchup), hold for the peak.
    """
    if timing.get("tier", 0) == 0:
        return True, str(timing.get("reason") or "Outside business hours")
    if timing.get("tier", 0) >= 2:
        return False, str(timing.get("reason") or "Peak window")
    if allow_late_catchup:
        return False, str(timing.get("reason") or "Late-day fallback")
    mins_next = timing.get("minutes_to_next_peak")
    if has_peak_peers:
        return True, f"{timing.get('reason')} - prioritizing prospects currently in peak reply window"
    if mins_next is not None and 0 < mins_next <= 120:
        return True, f"{timing.get('reason')} - holding {mins_next}m for next audience peak reply window"
    return False, str(timing.get("reason") or "Standard window")


def is_within_prospect_business_hours(
    location: str,
    allow_sundays: Optional[bool] = None,
    industry: Optional[str] = None,
    strict_peak: bool = False,
    campaign_id: Optional[int] = None,
    strategy_json: Optional[str] = None,
) -> Tuple[bool, str]:
    """Backwards-compatible tuple wrapper returning (allowed, explanation)."""
    res = evaluate_prospect_send_timing(
        location=location,
        allow_sundays=allow_sundays,
        industry=industry,
        campaign_id=campaign_id,
        strategy_json=strategy_json,
        strict_peak=strict_peak,
    )
    return bool(res["allowed"]), str(res["reason"])

