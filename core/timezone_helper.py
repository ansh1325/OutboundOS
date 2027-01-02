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
    # All standard industries strictly operate inside Weekdays 5:00 AM - 12:00 PM (Noon) local time.
    "dental": [(6.0, 9.25), (9.25, 11.95)],
    "dentist": [(6.0, 9.25), (9.25, 11.95)],
    "orthodont": [(6.0, 9.25), (9.25, 11.95)],
    "medical": [(6.0, 9.25), (9.25, 11.95)],
    "doctor": [(6.0, 9.25), (9.25, 11.95)],
    "clinic": [(6.0, 9.25), (9.25, 11.95)],
    "chiropract": [(6.0, 9.25), (9.25, 11.95)],
    "physical therapy": [(6.0, 9.25), (9.25, 11.95)],
    "physio": [(6.0, 9.25), (9.25, 11.95)],
    "medspa": [(7.0, 11.95)],
    "dermatol": [(7.0, 11.95)],
    "vet": [(6.0, 9.0), (9.0, 11.95)],
    "optometr": [(7.0, 11.95)],

    # Blue-Collar & Home Services: peak inbox reading before field dispatch & mid-morning desk check (5:00 AM - 12:00 PM)
    "water damage": [(5.0, 9.25), (9.25, 11.95)],
    "restoration": [(5.0, 9.25), (9.25, 11.95)],
    "mitigation": [(5.0, 9.25), (9.25, 11.95)],
    "remediation": [(5.0, 9.25), (9.25, 11.95)],
    "roofing": [(5.0, 9.25), (9.25, 11.95)],
    "roofer": [(5.0, 9.25), (9.25, 11.95)],
    "hvac": [(5.0, 9.25), (9.25, 11.95)],
    "plumbing": [(5.0, 9.25), (9.25, 11.95)],
    "plumber": [(5.0, 9.25), (9.25, 11.95)],
    "electric": [(5.0, 9.25), (9.25, 11.95)],
    "contractor": [(5.0, 9.25), (9.25, 11.95)],
    "landscap": [(5.0, 8.75), (8.75, 11.95)],
    "paint": [(5.5, 9.25), (9.25, 11.95)],
    "pest": [(5.5, 9.25), (9.25, 11.95)],
    "solar": [(6.0, 9.25), (9.25, 11.95)],
    "pool": [(6.0, 9.25), (9.25, 11.95)],
    "construction": [(5.5, 9.0), (9.0, 11.95)],

    "real estate": [(7.0, 10.0), (10.0, 11.95)],
    "realtor": [(7.0, 10.0), (10.0, 11.95)],
    "broker": [(7.0, 10.0), (10.0, 11.95)],
    "property manage": [(7.0, 10.0), (10.0, 11.95)],

    "saas": [(7.5, 10.0), (10.0, 11.95)],
    "software": [(7.5, 10.0), (10.0, 11.95)],
    "tech": [(7.5, 10.0), (10.0, 11.95)],
    "startup": [(7.5, 10.0), (10.0, 11.95)],
    "ai": [(7.5, 10.0), (10.0, 11.95)],

    "law": [(6.5, 9.5), (9.5, 11.95)],
    "legal": [(6.5, 9.5), (9.5, 11.95)],
    "attorney": [(6.5, 9.5), (9.5, 11.95)],
    "lawyer": [(6.5, 9.5), (9.5, 11.95)],

    "cpa": [(6.5, 9.5), (9.5, 11.95)],
    "account": [(6.5, 9.5), (9.5, 11.95)],
    "bookkeep": [(7.0, 10.0), (10.0, 11.95)],
    "tax": [(6.5, 9.5), (9.5, 11.95)],
    "wealth": [(6.5, 9.5), (9.5, 11.95)],
    "financial": [(6.5, 9.5), (9.5, 11.95)],
    "insurance": [(7.0, 10.0), (10.0, 11.95)],

    "restaurant": [(7.5, 11.25)],
    "bar": [(8.0, 11.25)],
    "cafe": [(8.5, 11.25)],
    "bakery": [(8.5, 11.25)],
    "cater": [(8.0, 11.25)],
    "hospitality": [(8.0, 11.5)],
    "hotel": [(7.5, 11.5)],

    "gym": [(5.0, 8.5), (8.5, 11.95)],
    "fitness": [(5.0, 8.5), (8.5, 11.95)],
    "crossfit": [(5.0, 8.5), (8.5, 11.95)],
    "yoga": [(6.0, 9.0), (9.0, 11.95)],
    "trainer": [(5.0, 8.5), (8.5, 11.95)],
    "pilates": [(6.0, 9.0), (9.0, 11.95)],

    "auto repair": [(6.0, 9.0), (9.0, 11.95)],
    "mechanic": [(6.0, 9.0), (9.0, 11.95)],
    "body shop": [(6.0, 9.0), (9.0, 11.95)],
    "dealership": [(7.0, 10.0), (10.0, 11.95)],
    "towing": [(5.5, 9.0), (9.0, 11.95)],

    "logistics": [(5.5, 8.5), (8.5, 11.95)],
    "freight": [(5.5, 8.5), (8.5, 11.95)],
    "trucking": [(5.5, 8.5), (8.5, 11.95)],

    "cleaning": [(7.5, 11.95)],
    "janitor": [(7.5, 11.95)],

    "ecommerce": [(8.0, 11.95)],
    "e-commerce": [(8.0, 11.95)],
    "retail": [(8.0, 11.95)],

    "architect": [(7.5, 11.95)],
    "engineering": [(7.5, 11.95)],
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


def _merge_windows(windows: List[Tuple[float, float]], max_end: float = 20.5) -> List[Tuple[float, float]]:
    clean: List[Tuple[float, float]] = []
    for s, e in windows:
        try:
            sf, ef = round(max(5.0, float(s)), 2), round(min(float(max_end), float(e)), 2)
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
    return _merge_windows(parsed, max_end=24.0)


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
        max_custom_end = max([20.5] + [float(w[1]) for w in custom_wins if len(w) >= 2])
        windows = _merge_windows(custom_wins + learned_wins, max_end=min(24.0, max_custom_end))
        source = "custom+learned" if learned_wins else "custom"
    elif industry_wins:
        morning_learned = _merge_windows([w for w in learned_wins if w[0] < 12.0], max_end=12.0)
        windows = _merge_windows(industry_wins + morning_learned, max_end=12.0)
        source = "learned+industry" if morning_learned else "industry"
    elif learned_wins:
        morning_learned = _merge_windows([w for w in learned_wins if w[0] < 12.0], max_end=12.0)
        windows = morning_learned or [(5.0, 12.0)]
        source = "learned" if morning_learned else "default"
    else:
        windows = [(5.0, 12.0)]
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
    Evaluates prospect local time: Weekdays only (Mon-Fri) from 5:00 AM to 12:00 PM (Noon)
    in the prospect's local timezone (unless explicitly overridden in strategy_json).
    """
    from config import settings
    allow_weekends = False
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
                allow_weekends = bool(prof.get("allow_weekends", allow_sundays))
            except Exception:
                allow_sundays = getattr(settings, "SEND_ON_SUNDAYS", False)
                allow_weekends = bool(allow_sundays)
        else:
            allow_sundays = getattr(settings, "SEND_ON_SUNDAYS", False)
            allow_weekends = bool(allow_sundays)
    else:
        if strategy_json is not None or campaign_id is not None:
            try:
                from core.campaign_profile import resolve_campaign_profile
                prof_w = resolve_campaign_profile(campaign_id=campaign_id, icp=industry or "", strategy_json=strategy_json)
                allow_weekends = bool(prof_w.get("allow_weekends", allow_sundays))
            except Exception:
                allow_weekends = bool(allow_sundays)
        else:
            allow_weekends = bool(allow_sundays)

    prospect_now, tz_name = get_prospect_local_time(location)
    hour_decimal = prospect_now.hour + (prospect_now.minute / 60.0)
    time_str = prospect_now.strftime("%I:%M %p %Z")
    aud = resolve_audience_windows(industry=industry, campaign_id=campaign_id, strategy_json=strategy_json)
    windows = aud["windows"]
    matched_key = aud["industry_key"]
    has_custom_override = aud["source"].startswith("custom")

    # Enforce optional per-campaign local start timestamp (e.g., "2027-01-01T00:00:00" for New Year rollouts)
    not_before_raw = ""
    if strategy_json is not None or campaign_id is not None:
        try:
            from core.campaign_profile import resolve_campaign_profile
            _prof_nb = resolve_campaign_profile(campaign_id=campaign_id, icp=industry or "", strategy_json=strategy_json)
            not_before_raw = str(_prof_nb.get("not_before_local") or "").strip()
        except Exception:
            not_before_raw = ""
    if not_before_raw:
        try:
            nb_dt = datetime.fromisoformat(not_before_raw.replace("Z", "+00:00"))
            wait_needed = (
                datetime.now(timezone.utc) < nb_dt.astimezone(timezone.utc)
                if nb_dt.tzinfo is not None
                else prospect_now.replace(tzinfo=None) < nb_dt
            )
            if wait_needed:
                return {
                    "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
                    "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
                    "reason": f"Waiting for {nb_dt.strftime('%Y-%m-%d %H:%M')} in {tz_name} ({time_str})",
                }
        except Exception:
            pass

    in_peak = any(start <= hour_decimal < end for start, end in windows)
    # Strict Weekdays Only rule (Mon-Fri) unless explicitly opted-in via allow_weekends / allow_sundays
    is_sat = (prospect_now.weekday() == 5)
    is_sun = (prospect_now.weekday() == 6)
    if (is_sat and not allow_weekends) or (is_sun and not (allow_sundays or allow_weekends)):
        day_lbl = "Saturday" if is_sat else "Sunday"
        return {
            "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
            "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
            "reason": f"{day_lbl} in {tz_name} ({time_str}) - Weekdays only (5 AM - noon {tz_name})",
        }
    if is_sat or is_sun:
        day_lbl = "Saturday" if is_sat else "Sunday"
        wknd_open = in_peak if has_custom_override else (5.0 <= hour_decimal < 12.0)
        if wknd_open:
            return {
                "allowed": True, "is_peak": True, "tier": 2, "hour_decimal": hour_decimal,
                "minutes_to_next_peak": 0, "windows": windows, "source": aud["source"],
                "reason": f"{day_lbl} {time_str} in {tz_name} (Weekend override active)",
            }
        return {
            "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
            "minutes_to_next_peak": None, "windows": windows, "source": aud["source"],
            "reason": f"{day_lbl} {time_str} in {tz_name} (Outside weekend send window)",
        }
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
            "reason": f"{time_str} in {tz_name} (Weekday 5 AM-noon peak [{aud['source']}: {matched_key}])",
        }

    if matched_key in ("restaurant", "bar", "cafe", "cater", "bakery") and hour_decimal >= 11.25:
        return {
            "allowed": False, "is_peak": False, "tier": 0, "hour_decimal": hour_decimal,
            "minutes_to_next_peak": mins_to_next, "windows": windows, "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Holding: Lunch service rush for {matched_key})",
        }

    if has_custom_override and (not strict_peak) and (5.0 <= hour_decimal <= 17.5):
        return {
            "allowed": True,
            "is_peak": False,
            "tier": 1,
            "hour_decimal": hour_decimal,
            "minutes_to_next_peak": mins_to_next,
            "windows": windows,
            "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Custom window fallback for {matched_key})",
        }

    # Standard Weekday 5:00 AM - 12:00 PM (Noon) Window ONLY
    if (not strict_peak) and (5.0 <= hour_decimal < 12.0):
        return {
            "allowed": True,
            "is_peak": True,
            "tier": 2,
            "hour_decimal": hour_decimal,
            "minutes_to_next_peak": 0,
            "windows": windows,
            "source": aud["source"],
            "reason": f"{time_str} in {tz_name} (Weekday 5 AM - noon window)",
        }

    return {
        "allowed": False,
        "is_peak": False,
        "tier": 0,
        "hour_decimal": hour_decimal,
        "minutes_to_next_peak": mins_to_next,
        "windows": windows,
        "source": aud["source"],
        "reason": f"{time_str} in {tz_name} (Held: sends weekdays 5:00 AM - 12:00 PM local)",
    }


def get_tz_short_label(tz_name: str, ref_dt: Optional[datetime] = None) -> str:
    """Returns clean human timezone label (ET, CT, MT, MST, PT, GMT/BST, AET, etc.)."""
    clean_tz = (tz_name or "America/New_York").strip()
    mapping = {
        "America/New_York": "ET",
        "America/Detroit": "ET",
        "America/Indiana/Indianapolis": "ET",
        "America/Toronto": "ET",
        "America/Chicago": "CT",
        "America/Denver": "MT",
        "America/Phoenix": "MST",
        "America/Los_Angeles": "PT",
        "America/Vancouver": "PT",
        "America/Anchorage": "AKT",
        "Pacific/Honolulu": "HT",
    }
    if clean_tz in mapping:
        return mapping[clean_tz]
    if ref_dt is not None:
        abbr = ref_dt.strftime("%Z").strip()
        if abbr:
            return abbr
    return clean_tz.split("/")[-1].replace("_", " ")


def suggest_two_exact_times_in_prospect_tz(location: str, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Returns two exact booking slots in the prospect's local timezone (NO booking links),
    defaulting to the exact same day whenever they reply before mid-afternoon on a weekday.
    """
    from datetime import timedelta as _td
    tz_str = resolve_prospect_timezone(location)
    try:
        tz = zoneinfo.ZoneInfo(tz_str)
    except Exception:
        tz = zoneinfo.ZoneInfo("America/New_York")
        tz_str = "America/New_York"

    base_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if base_utc.tzinfo is None:
        base_utc = base_utc.replace(tzinfo=timezone.utc)
    local_now = base_utc.astimezone(tz)
    tz_lbl = get_tz_short_label(tz_str, local_now)

    def _fmt_time(dt_obj: datetime) -> str:
        s = dt_obj.strftime("%I:%M %p").lstrip("0")
        return f"{s} {tz_lbl}"

    # Same-day booking whenever it is a weekday and at least ~2h remain before 5:00 PM local
    is_weekday = local_now.weekday() < 5
    minute_total = local_now.hour * 60 + local_now.minute
    if is_weekday and minute_total < (15 * 60):
        # First slot: next :00/:30 boundary at least 60 minutes from now (or 9:00 AM if super early)
        start_mins = max(9 * 60, ((minute_total + 60 + 29) // 30) * 30)
        slot2_mins = min(16 * 60 + 30, start_mins + 120)
        if slot2_mins - start_mins < 60:
            start_mins = max(9 * 60, slot2_mins - 90)
        s1_dt = local_now.replace(hour=start_mins // 60, minute=start_mins % 60, second=0, microsecond=0)
        s2_dt = local_now.replace(hour=slot2_mins // 60, minute=slot2_mins % 60, second=0, microsecond=0)
        s1_txt = _fmt_time(s1_dt)
        s2_txt = _fmt_time(s2_dt)
        return {
            "is_same_day": True,
            "day_label": "today",
            "tz_name": tz_str,
            "tz_abbr": tz_lbl,
            "local_time_str": _fmt_time(local_now),
            "slot_1": f"today at {s1_txt}",
            "slot_2": f"today at {s2_txt}",
            "slots_phrase": f"today at {s1_txt} or {s2_txt}",
        }

    # Otherwise advance to next business weekday morning in prospect's local timezone
    next_day = local_now + _td(days=1)
    while next_day.weekday() >= 5:
        next_day += _td(days=1)
    day_diff = (next_day.date() - local_now.date()).days
    day_word = "tomorrow" if day_diff == 1 else next_day.strftime("%A")
    s1_dt = next_day.replace(hour=9, minute=30, second=0, microsecond=0)
    s2_dt = next_day.replace(hour=11, minute=30, second=0, microsecond=0)
    s1_txt = _fmt_time(s1_dt)
    s2_txt = _fmt_time(s2_dt)
    return {
        "is_same_day": False,
        "day_label": day_word,
        "tz_name": tz_str,
        "tz_abbr": tz_lbl,
        "local_time_str": _fmt_time(local_now),
        "slot_1": f"{day_word} at {s1_txt}",
        "slot_2": f"{day_word} at {s2_txt}",
        "slots_phrase": f"{day_word} at {s1_txt} or {s2_txt}",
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

