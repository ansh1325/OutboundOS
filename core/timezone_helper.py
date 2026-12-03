import re
import zoneinfo
from datetime import datetime
from typing import Tuple, Optional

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

    # Pacific Time (America/Los_Angeles)
    "CA": "America/Los_Angeles", "NV": "America/Los_Angeles", "OR": "America/Los_Angeles", "WA": "America/Los_Angeles"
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
}

def resolve_prospect_timezone(location: str) -> str:
    """
    Resolves any prospect location (e.g. 'Dallas, TX', 'Miami, FL', 'London, UK', 'Plumber in Seattle')
    to an exact IANA timezone string. Defaults to America/New_York (US Eastern standard).
    """
    if not location:
        return "America/New_York"

    clean_loc = location.strip().lower()

    # 1. Check explicit 2-letter US state code BEFORE city names so 'Birmingham, AL' never hits 'Birmingham, UK'.
    # Require comma+2-letters (any case) OR uppercase 2-letters so lowercase 'in'/'or'/'me' never false-match Indiana/Oregon/Maine.
    state_match = re.search(r'(?:,\s*([A-Za-z]{2})\b|\b([A-Z]{2})\b)', location)
    if state_match:
        state_code = (state_match.group(1) or state_match.group(2)).upper()
        if state_code in STATE_TO_TZ:
            return STATE_TO_TZ[state_code]

    # 2. Check full US state names with word boundaries
    state_names = {
        "texas": "America/Chicago", "california": "America/Los_Angeles", "florida": "America/New_York",
        "new york": "America/New_York", "illinois": "America/Chicago", "georgia": "America/New_York",
        "north carolina": "America/New_York", "pennsylvania": "America/New_York", "ohio": "America/New_York",
        "michigan": "America/Detroit", "arizona": "America/Phoenix", "colorado": "America/Denver",
        "washington": "America/Los_Angeles", "massachusetts": "America/New_York", "virginia": "America/New_York",
        "oregon": "America/Los_Angeles", "nevada": "America/Los_Angeles", "indiana": "America/Indiana/Indianapolis",
    }
    for name, tz in state_names.items():
        if re.search(r'\b' + re.escape(name) + r'\b', clean_loc):
            return tz

    # 3. Check international cities/countries
    for key, tz in CITY_COUNTRY_TO_TZ.items():
        if re.search(r'\b' + re.escape(key) + r'\b', clean_loc):
            return tz

    # 4. Check major US cities (even without ', ST' or inside multi-metro labels)
    for city, tz in US_CITY_TO_TZ.items():
        if re.search(r'\b' + re.escape(city) + r'\b', clean_loc):
            return tz

    # Default to US Eastern as common business standard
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

    # 2. Blue-Collar & Home Services:
    # Early shop prep before truck roll (6:45-8:45 AM) & end-of-day office invoicing (4:45-7:30 PM)
    "water damage": [(6.75, 8.75), (16.75, 19.5)],
    "restoration": [(6.75, 8.75), (16.75, 19.5)],
    "mitigation": [(6.75, 8.75), (16.75, 19.5)],
    "remediation": [(6.75, 8.75), (16.75, 19.5)],
    "roofing": [(6.75, 8.75), (16.75, 19.5)],
    "roofer": [(6.75, 8.75), (16.75, 19.5)],
    "hvac": [(6.75, 8.75), (16.75, 19.5)],
    "plumbing": [(6.75, 8.75), (16.75, 19.5)],
    "plumber": [(6.75, 8.75), (16.75, 19.5)],
    "electric": [(6.75, 8.75), (16.75, 19.5)],
    "contractor": [(6.75, 8.75), (16.75, 19.5)],
    "landscap": [(6.5, 8.5), (16.5, 19.0)],
    "paint": [(6.75, 8.75), (16.75, 19.5)],
    "pest": [(7.0, 8.75), (16.5, 19.0)],
    "solar": [(7.5, 9.0), (16.5, 19.0)],
    "pool": [(7.0, 8.75), (16.5, 19.0)],
    "construction": [(6.75, 8.75), (16.5, 19.0)],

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
        if re.search(r'\b' + re.escape(key), lower_text):
            return key
    return None

def is_within_prospect_business_hours(location: str, allow_sundays: Optional[bool] = None, industry: Optional[str] = None) -> Tuple[bool, str]:
    """
    Checks if it is currently safe sending hours in the PROSPECT'S local timezone.
    - Adapts dynamically to 30+ industry peak engagement windows
    - Mon-Sat: Standard 8:30 AM to 5:30 PM (or specific peak windows if industry provided)
    - Sunday: If enabled, allows 10:00 AM to 8:30 PM (capturing high-open Sunday evening prep window)
    """
    from config import settings
    if allow_sundays is None:
        allow_sundays = getattr(settings, "SEND_ON_SUNDAYS", True)

    prospect_now, tz_name = get_prospect_local_time(location)
    hour_decimal = prospect_now.hour + (prospect_now.minute / 60.0)
    time_str = prospect_now.strftime("%I:%M %p %Z")
    
    # Sunday = 6
    if prospect_now.weekday() == 6:
        if not allow_sundays:
            return False, f"Sunday in {tz_name} ({time_str}) - Sunday sending disabled"
        
        # For 24/7 emergency & restoration trades, morning window opens at 8:00 AM; general B2B is 10:00 AM
        is_emergency = False
        if industry:
            ind_lower = industry.lower()
            if any(k in ind_lower for k in ("water damage", "restoration", "mitigation", "remediation", "emergency", "plumb", "flood")):
                is_emergency = True

        min_sunday_hour = 8.0 if is_emergency else 10.0
        in_sunday_window = min_sunday_hour <= hour_decimal <= 20.5
        if in_sunday_window:
            return True, f"Sunday {time_str} in {tz_name} (Active Sunday outreach window for {'emergency trade' if is_emergency else 'general B2B'})"
        else:
            return False, f"Sunday {time_str} in {tz_name} (Outside Sunday {int(min_sunday_hour)}am - 8:30pm window, holds safely)"

    # Check Industry-Specific Peak Window if industry hint is provided
    if industry:
        ind_clean = industry.lower()
        matched_windows = None
        matched_key = None
        sorted_keys = sorted(INDUSTRY_PEAK_WINDOWS.keys(), key=len, reverse=True)
        for key in sorted_keys:
            if re.search(r'\b' + re.escape(key), ind_clean):
                matched_windows = INDUSTRY_PEAK_WINDOWS[key]
                matched_key = key
                break
        
        if matched_windows:
            in_peak = any(start <= hour_decimal <= end for start, end in matched_windows)
            if in_peak:
                return True, f"{time_str} in {tz_name} (Peak engagement window for {matched_key})"
            else:
                # If it's a sensitive industry (e.g. restaurant during lunch rush), strictly hold for peak
                if matched_key in ("restaurant", "bar", "cafe", "cater", "bakery"):
                    return False, f"{time_str} in {tz_name} (Holding: Service rush for {matched_key}. Peak window: 2:00 PM - 4:45 PM)"
                
                # For other industries, allow broader standard business hours as fallback
                if 8.5 <= hour_decimal <= 17.5:
                    return True, f"{time_str} in {tz_name} (Standard business window for {matched_key})"
                return False, f"{time_str} in {tz_name} (Outside business hours for {matched_key}, holding safely)"

    # Mon - Sat Standard Safe Business Window: 8:30 AM (8.5) to 5:30 PM (17.5)
    in_window = 8.5 <= hour_decimal <= 17.5
    
    if in_window:
        return True, f"{time_str} in {tz_name} (Standard business window)"
    else:
        return False, f"{time_str} in {tz_name} (Outside 8:30am - 5:30pm window, holds safely)"

