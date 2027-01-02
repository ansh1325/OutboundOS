import asyncio
import re
import smtplib
import time
from urllib.parse import urlparse
import dns.resolver
from ddgs import DDGS
import httpx
from bs4 import BeautifulSoup
from typing import List, Dict, Any, Optional, Set, Tuple
from database import get_connection, save_lead, save_outreach, get_system_state, set_system_state, is_email_suppressed
from core.notifier import notifier

EMAIL_REGEX = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,12}\b')
PHONE_REGEX = re.compile(r'(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)[-.\s]?\d{3}[-.\s]?\d{4}|\d{3}[-.\s]\d{3}[-.\s]\d{4})(?!\d)')
OWNER_TITLE_REGEX = re.compile(
    r'\b(?i:Owner|Founder|Co-?Founder|President|CEO|Master Plumber|Master Restorer|Managing Partner|Director|General Manager)\s*[:\-–]?\s*([A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15})?)'
    r'|([A-Z][a-z]{1,15}\s+[A-Z][a-z]{1,15})\s*,\s*(?i:Owner|Founder|Co-?Founder|President|CEO|Master Plumber|Master Restorer|Managing Partner|Director|General Manager)'
    r'|(?i:owned and operated|locally owned|owned|founded|started|operated|run)\s+by\s+([A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15})?)'
    r'|\b(?:Hi|Hello|Hey),?\s+I[\'’]?m\s+([A-Z][a-z]{2,14}(?:\s+[A-Z][a-z]{2,15})?)'
    r'|\b[Mm]y\s+name\s+is\s+([A-Z][a-z]{2,14}(?:\s+[A-Z][a-z]{2,15})?)'
)

_COMMON_US_FIRST_NAMES = {
    "aaron", "adam", "alan", "albert", "alex", "allen", "andrew", "andy", "anthony", "arthur", "austin",
    "barry", "ben", "benjamin", "bill", "billy", "blake", "bob", "bobby", "brad", "bradley", "brandon", "brent", "brett", "brian", "bruce", "bryan", "bryce",
    "caleb", "cameron", "carl", "carlos", "casey", "chad", "charles", "charlie", "chase", "chris", "christian", "chuck", "clark", "clay", "cliff", "clint", "cody", "cole", "colin", "connor", "corey", "cory", "craig", "curtis",
    "dale", "dalton", "damon", "dan", "daniel", "danny", "darrell", "darren", "dave", "david", "dean", "dennis", "derek", "devin", "don", "donald", "doug", "douglas", "drew", "dustin", "dylan",
    "earl", "ed", "eddie", "edward", "eli", "elijah", "elliot", "eric", "erik", "ernest", "ethan", "evan",
    "frank", "fred", "freddy",
    "gabe", "gabriel", "garrett", "gary", "gavin", "gene", "george", "gerald", "glenn", "gordon", "grant", "greg", "gregory", "guy",
    "harold", "harrison", "harry", "heath", "henry", "howard", "hunter",
    "ian", "isaac", "ivan",
    "jack", "jacob", "jake", "james", "jamie", "jared", "jason", "jay", "jeff", "jeffrey", "jeremy", "jerry", "jesse", "jim", "jimmy", "joe", "joel", "joey", "john", "johnny", "jon", "jonathan", "jordan", "jorge", "jose", "joseph", "josh", "joshua", "juan", "justin",
    "karl", "keith", "kelly", "ken", "kenneth", "kenny", "kent", "kevin", "kirk", "kurt", "kyle",
    "lance", "larry", "lauren", "lee", "leo", "leon", "levi", "lewis", "liam", "logan", "lonnie", "lou", "louis", "lucas", "luis", "luke",
    "marc", "marcus", "mark", "marshall", "martin", "marty", "mason", "matt", "matthew", "max", "michael", "mike", "miles", "mitch", "mitchell", "morgan",
    "nate", "nathan", "neil", "nelson", "nick", "nicholas", "noah", "nolan", "norman",
    "oliver", "omar", "oscar", "owen",
    "parker", "pat", "patrick", "paul", "pete", "peter", "phil", "philip", "phillip", "preston",
    "quentin", "quinn",
    "randall", "randy", "ray", "raymond", "reid", "rex", "ricardo", "rich", "richard", "rick", "ricky", "riley", "rob", "robert", "roberto", "robin", "rod", "rodney", "roger", "ron", "ronald", "ronnie", "ross", "roy", "russ", "russell", "ryan",
    "sam", "samuel", "scott", "sean", "seth", "shane", "shannon", "shaun", "shawn", "spencer", "stan", "stanley", "stephen", "steve", "steven", "stewart", "stuart",
    "tanner", "taylor", "ted", "terry", "thomas", "tim", "timothy", "todd", "tom", "tommy", "tony", "travis", "trent", "trevor", "troy", "tyler",
    "victor", "vincent", "vince",
    "wade", "wallace", "walter", "warren", "wayne", "wes", "wesley", "will", "william", "willie", "wyatt", "zach", "zachary", "zack",
    "alexandria", "amanda", "amber", "amy", "angela", "anna", "ashley", "barbara", "beth", "brenda", "brittany", "brooke", "carol", "caroline", "catherine", "cheryl", "christina", "christine", "claire", "cristina", "cynthia", "dana", "danielle", "debbie", "deborah", "diana", "diane", "donna", "elizabeth", "emily", "erica", "erin", "hannah", "heather", "helen", "holly", "jackie", "jadin", "jamie", "janet", "jennifer", "jenny", "jessica", "jill", "joan", "julie", "karen", "kate", "katherine", "kathleen", "kathy", "katie", "kelsey", "kelly", "kim", "kimberly", "kristen", "kristin", "laura", "lauren", "leslie", "linda", "lisa", "lori", "maria", "marie", "martha", "marvin", "mary", "megan", "melanie", "melissa", "michelle", "molly", "monica", "nancy", "natalie", "nicole", "pam", "pamela", "patricia", "paula", "rachel", "rebecca", "renee", "robin", "rusty", "samantha", "sandra", "sara", "sarah", "sharon", "stacey", "stephanie", "susan", "tammy", "teresa", "tiffany", "tracy", "tricia", "valerie", "vanessa", "wendy", "kael", "erick",
}


def infer_owner_from_email(email: str, company_name: str = "", plain_text: str = "") -> str:
    """Safely extracts a real person first name from a personal business/founder email without guessing roles."""
    em = (email or "").strip().lower()
    if "@" not in em:
        return ""
    local, dom = em.split("@", 1)
    if local in {p.rstrip("@") for p in GENERIC_ROLE_PREFIXES} or any(
        bad in local for bad in ("noreply", "admin", "support", "contact", "office", "info", "sales", "team", "service", "dispatch", "estimates", "quote", "quotes", "billing", "careers", "jobs", "help")
    ):
        return ""
    # Split john.smith / john_smith / dan / josh
    parts = [p for p in re.split(r"[._\-0-9]+", local) if p.isalpha() and len(p) >= 3]
    is_free = dom in FREE_EMAIL_DOMAINS
    if parts:
        first_cand = parts[0]
        if first_cand in _COMMON_US_FIRST_NAMES:
            # Guard ambiguous dictionary nouns on free webmail unless corroborated by company/site text
            ambiguous = {"mark", "bill", "pat", "dean", "grant", "chase", "clay", "cole", "max", "roy", "art", "wade", "lane", "parker", "taylor"}
            co_low = (company_name or "").lower()
            txt_low = (plain_text or "").lower()
            if (not is_free) or (first_cand in co_low) or bool(re.search(rf"\b{re.escape(first_cand)}\b", txt_low)):
                if first_cand not in ambiguous or (first_cand in co_low) or bool(re.search(rf"\b{re.escape(first_cand)}\b", txt_low)):
                    return first_cand.capitalize()
    # Handle concatenated personal prefix like 'brentschey@gmail.com' when 'Brent' is in company_name
    if len(local) >= 4:
        for fn in _COMMON_US_FIRST_NAMES:
            if len(fn) >= 4 and local.startswith(fn):
                rest = local[len(fn):]
                co_low = (company_name or "").lower()
                if (fn in co_low) and (not rest or rest[0] in "._-" or (rest.isalpha() and len(rest) >= 3)):
                    return fn.capitalize()
    return ""

FREE_EMAIL_DOMAINS = {
    'gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com', 'aol.com', 'icloud.com', 'live.com', 'msn.com'
}

BLOCKED_DOMAINS = [
    'servpro', 'puroclean', 'pauldavis', 'servicemaster', '911restoration',
    '1800waterdamage', '1-800boardup', '1800boardup', 'boardup', 'hoopercorp',
    'restoration1', 'restorationone', 'advantaclean', 'mrrooter', 'rooter2',
    'rainbowintl', 'belfor', 'blackmonmooring', 'rotorooter', 'firstonsite', 'blusky', 'rytech',
    'coit.com', 'atirestoration', 'cottongds', 'stanleysteemer', 'drymedic', 'steamatic', 'alacrity',
    'yelp.com', 'angi.com', 'thumbtack.com', 'bbb.org', 'homeadvisor', 'yellowpages', 'bing.com',
    'google.com', 'googleadservices.com', 'facebook.com', 'linkedin.com', 'instagram.com',
    'x.com', 'twitter.com', 'tiktok.com', 'skool.com', 'reddit.com', 'quora.com', 'youtube.com',
    'mapquest.com', 'expertise.com', 'porch.com', 'nextdoor.com', 'indeed.com',
    'restorenearme', 'restorationlocal', 'restopros', 'waterdamagelocal', 'directcolors', 'bark.com', 'houzz.com',
    'chamber.', 'chamberofcommerce', '.gov', '.edu', 'association', 'directory', 'informationsite',
    'listcentral.us', 'plumberdirectory', 'buildzoom', 'alignable', 'trustpilot', 'hotfrog',
    'brownbook', 'cylex', 'merchantcircle', 'citysearch', 'foursquare', 'mapcarta', 'threebestrated',
    'bestprosintown', 'bizapedia', 'dnb.com', 'opencorporates', 'zoominfo', 'apollo.io',
    'forbes.com', 'bobvila', 'thisoldhouse', 'nerdwallet', 'iicrc.org',
    'restoreradar', 'birdeye', 'upcity', 'clutch.co', 'superpages', 'manta.com', 'kompass', 'hubbiz',
    'modernize.com', 'contractor-network', 'homeguide', 'networx', 'improvenet', 'homepro-usa',
    'wixsite.', 'weebly.', 'godaddysites.', 'square.site', 'blogspot.', 'wordpress.com', 'sites.google.', 'webnode.', 'jimdo.',
    'panasonic.', 'samsung.', 'lg.', 'sony.', 'whirlpool.', 'honeywell.', 'bosch.', 'kohler.',
    'homedepot.', 'lowes.', 'walmart.', 'amazon.', 'costco.', 'target.', 'wayfair.',
    'zipappointments', 'calendly.', 'acuityscheduling.', 'setmore.', 'appointy.', 'oncehub.', 'chilipiper.',
    'zendesk.', 'freshdesk.', 'intercom.', 'salesforce.', 'hubspot.', 'servicetitan.', 'housecallpro.', 'jobber.',
    'firstpost.', 'timesofindia.', 'indiatimes.', 'ndtv.', 'hindustantimes.', 'indianexpress.',
    'meesho.', 'pmsuryaghar.', 'indiamart.', 'justdial.', 'sulekha.', 'tradeindia.',
]

GENERIC_ROLE_PREFIXES = (
    'info@', 'contact@', 'office@', 'support@', 'admin@', 'service@', 'sales@', 'hello@',
    'custservice@', 'customerservice@', 'customercare@', 'quotes@', 'reception@', 'dispatch@', 'estimates@', 'inquiries@',
    'inquiry@', 'team@', 'mail@', 'booking@', 'workorders@', 'frontdesk@', 'billing@',
)
HIGH_BOUNCE_ROLE_PREFIXES = (
    'contact@', 'inquiries@', 'inquiry@', 'admin@', 'support@', 'reception@',
    'booking@', 'workorders@', 'frontdesk@',
)
BUREAUCRATIC_PREFIXES = ('custservice@', 'customerservice@', 'customercare@', 'quotes@', 'reception@', 'inquiry@', 'support@')

_NON_PERSONAL_LOCAL_WORDS = {
    "info", "contact", "office", "support", "admin", "administrator", "service", "services",
    "sales", "hello", "hi", "hey", "team", "mail", "email", "enquiries", "enquiry",
    "inquiries", "inquiry", "quotes", "quote", "estimates", "estimate", "booking", "bookings",
    "appointments", "appointment", "dispatch", "workorders", "frontdesk", "reception",
    "billing", "accounts", "accounting", "finance", "careers", "career", "jobs", "job",
    "hr", "hiring", "talent", "recruiting", "recruitment", "press", "media", "pr",
    "marketing", "partners", "partnership", "founders", "owners", "management", "exec",
    "board", "help", "care", "customers", "custservice", "customerservice", "customercare",
    "clients", "client", "feedback", "newsletter", "notifications", "alerts", "noreply",
    "no-reply", "donotreply", "webmaster", "postmaster", "hostmaster", "legal", "privacy",
    "compliance", "security", "abuse", "general", "studio", "agency", "clinic", "shop",
    "store", "orders", "order", "returns", "warranty", "parts", "repair", "repairs",
    "emergency", "plumbing", "roofing", "hvac", "restoration", "dental", "chiro",
    "consulting", "solutions", "group", "company", "corp", "llc", "inc", "hq", "desk",
    "front", "staff", "members", "membership", "community", "events", "ads", "seo", "dev",
    "tech", "ops", "operations", "connect", "ask", "welcome", "inbox", "concierge",
    "patient", "patients", "schedule", "scheduling", "vendor", "vendors", "supplier",
    "directory", "web", "site", "website", "social", "editorial", "editor", "news",
    "law", "legal", "firm", "tax", "cpa", "practice", "records", "claims", "referrals",
    "referral", "intake", "payments", "payroll", "audit", "insurance", "associates",
    "partner", "veterinary", "vet", "doctor", "doctors", "medical", "medicine",
    "health", "wellness", "therapy", "counseling", "optometry", "chiropractic",
    "orthodontics", "smile", "smiles", "braces", "ortho", "wealth", "advisors", "advisory",
    "capital", "realty", "homes", "properties", "property", "leasing", "rentals", "rental",
    "design", "build", "architects", "architecture", "engineering", "creative", "digital",
    "consult", "newpatient", "donations", "donate", "volunteer", "apply", "join",
    "receptionist", "assistant", "desk", "main", "generalinfo", "clinicinfo",
    "certs", "cert", "corporate", "corp", "development", "dev", "foundation", "alumni",
    "registrar", "admissions", "policies", "policy", "underwriting", "dispatching",
    "boston", "brooklyn", "manhattan", "queens", "chicago", "austin", "dallas", "houston",
    "miami", "orlando", "tampa", "atlanta", "charlotte", "nashville", "denver", "phoenix",
    "seattle", "portland", "sacramento", "london", "manchester", "birmingham", "edinburgh",
    "bristol", "dublin", "toronto", "vancouver", "calgary", "montreal", "ottawa", "sydney",
    "melbourne", "brisbane", "perth", "newyork", "losangeles", "sandiego", "sanfrancisco",
}

_NON_PERSONAL_SUBSTRINGS = (
    "contact", "support", "noreply", "no-reply", "donotreply", "billing",
    "frontdesk", "reception", "webmaster", "postmaster", "cares",
    "appointments", "membership", "development", "corporate", "admissions",
    "enquiries", "inquiries", "bookings", "newpatient",
)


def is_personal_owner_email(email: str, decision_maker: str = "") -> bool:
    """
    Returns True strictly when an email represents a real human person/owner
    rather than a generic business, role, department, or service inbox.
    """
    em = (email or "").strip().lower()
    if not em or "@" not in em:
        return False
    if not is_clean_lead_email(em, allow_career_roles=False, allow_global_tlds=True, is_restoration=False):
        return False

    local, dom = em.split("@", 1)
    local = local.strip().split("+", 1)[0]
    dom = dom.strip()
    if not local or len(local) < 2 or len(local) > 36:
        return False
    if em.startswith(GENERIC_ROLE_PREFIXES) or em.startswith(HIGH_BOUNCE_ROLE_PREFIXES):
        return False
    # Reject numeric-heavy business aliases (e.g. 247plumbing@, service1@, store02@)
    if sum(ch.isdigit() for ch in local) >= 1:
        return False

    tokens = [t for t in re.split(r"[._-]+", local) if t]
    if not tokens or len(tokens) > 3:
        return False
    if local in _NON_PERSONAL_LOCAL_WORDS or any(t in _NON_PERSONAL_LOCAL_WORDS for t in tokens):
        return False
    if any(sub in local for sub in _NON_PERSONAL_SUBSTRINGS):
        return False

    dom_root = dom.split(".", 1)[0] if "." in dom else dom
    from core.clean_copywriter import _safe_first_name
    dm_clean = (decision_maker or "").strip()
    dm_first = _safe_first_name(dm_clean)
    dm_tokens = [re.sub(r"[^a-z]", "", p.lower()) for p in re.split(r"\s+", dm_clean) if len(re.sub(r"[^a-z]", "", p.lower())) >= 2]
    dm_tokens = [t for t in dm_tokens if t not in {"dr", "mr", "ms", "mrs", "owner", "founder", "team", "unknown", "ceo"}]

    # For free webmail (gmail/yahoo/outlook), strictly require a verified real owner name matching the local-part
    if dom in FREE_EMAIL_DOMAINS:
        if not dm_first or not dm_tokens:
            return False
        local_alpha = re.sub(r"[^a-z]", "", local)
        return any(len(tok) >= 3 and tok in local_alpha for tok in dm_tokens)

    # Custom domain: never treat bare company brand/domain alias (acme@acme.com) as a personal email unless verified owner name
    if len(dom_root) >= 4 and local == dom_root and not (dm_first and dm_first.lower() == local):
        return False

    if dm_tokens:
        local_alpha = re.sub(r"[^a-z]", "", local)
        if any(len(tok) >= 3 and tok in local_alpha for tok in dm_tokens):
            return True
        if len(dm_tokens) >= 2 and (local_alpha == (dm_tokens[0][0] + dm_tokens[-1]) or local_alpha == (dm_tokens[0] + dm_tokens[-1][0])):
            return True

    # Accept crisp single/hyphenated human name handles on custom domains (e.g. john@, sarah.miller@, jsmith@)
    if re.fullmatch(r"[a-z]{2,15}(?:[._-][a-z]{2,15})?", local):
        first_tok = tokens[0]
        if len(tokens) == 2 and all(t.isalpha() for t in tokens):
            return True
        if _safe_first_name(first_tok):
            return True
        if 3 <= len(first_tok) <= 12 and infer_owner_from_email(em):
            return True
    return False


def _score_lead_priority(
    email: str,
    decision_maker: str,
    pitch_angle: str = "",
    source: str = "web_serp",
    phone: str = "",
    recency_delta: float = 0.0,
    has_social: bool = False,
    active_90d: bool = False,
    review_count: int = 0,
) -> float:
    """Scores leads 0-100 strongly prioritizing custom business domains & verified owner names over free webmail."""
    score = 70.0
    em = (email or "").lower().strip()
    dom = em.split("@", 1)[1] if "@" in em else ""
    is_freemail = dom in FREE_EMAIL_DOMAINS
    if any(em.startswith(p) for p in BUREAUCRATIC_PREFIXES):
        score = 34.0
    elif any(em.startswith(p) for p in HIGH_BOUNCE_ROLE_PREFIXES):
        score = 40.0
    elif any(em.startswith(p) for p in GENERIC_ROLE_PREFIXES):
        score = 56.0 if not is_freemail else 40.0
    else:
        score += 6.0 if is_freemail else 16.0
    if is_freemail:
        score -= 22.0

    dm_low = (decision_maker or "").strip().lower()
    has_named_dm = bool(dm_low and dm_low not in ("owner", "team", "unknown", "", "master plumber", "hiring team"))
    if has_named_dm:
        score += 7.0

    pa_low = (pitch_angle or "").lower()
    if any(sig in pa_low for sig in (
        "missed-call", "voicemail", "never called back", "24/7", "after hours",
        "emergency dispatch", "without instant chat", "no instant chat",
        "no self-booking", "active ad", "bottleneck hiring", "intake",
        "active on linkedin", "active on x",
    )):
        score += 7.0
    elif pitch_angle:
        score += 3.0

    if source in ("buying_signal", "hiring_intent", "apollo_api", "linkedin_90d", "x_recent", "github_90d", "hn_recent", "news_90d"):
        score += 8.0
    elif source in ("google_maps", "bbb_verified"):
        score += 5.0
    if phone:
        score += 3.0
    if active_90d:
        score += 3.0
    if has_social:
        score += 2.0
    rev_cnt = int(review_count or 0)
    if 5 <= rev_cnt < 100:
        score += 5.0
    elif rev_cnt >= 300:
        score -= 12.0
    if recency_delta:
        score += float(recency_delta)
    if is_freemail and not has_named_dm:
        score = min(score, 66.0)
    return max(30.0, min(100.0, score))

# 240+ High-Priority US Metros & Suburban Hubs ranked by water loss risk, storm frequency & population
TARGET_METROS = [
    # Texas (High weather loss / freeze / storm)
    ("Houston", "TX"), ("Dallas", "TX"), ("Austin", "TX"), ("San Antonio", "TX"), ("Fort Worth", "TX"),
    ("Plano", "TX"), ("Arlington", "TX"), ("Frisco", "TX"), ("McKinney", "TX"), ("Irving", "TX"),
    ("Garland", "TX"), ("Grand Prairie", "TX"), ("El Paso", "TX"), ("Lubbock", "TX"), ("Amarillo", "TX"),
    ("Corpus Christi", "TX"), ("Beaumont", "TX"), ("Waco", "TX"), ("Tyler", "TX"), ("Denton", "TX"),
    # Florida (Hurricane / flood / moisture)
    ("Tampa", "FL"), ("Orlando", "FL"), ("Jacksonville", "FL"), ("Miami", "FL"), ("St. Petersburg", "FL"),
    ("Clearwater", "FL"), ("Fort Lauderdale", "FL"), ("Cape Coral", "FL"), ("Sarasota", "FL"), ("Fort Myers", "FL"),
    ("Naples", "FL"), ("Pensacola", "FL"), ("Tallahassee", "FL"), ("Gainesville", "FL"), ("Lakeland", "FL"),
    ("Bradenton", "FL"), ("Port St. Lucie", "FL"), ("Boca Raton", "FL"), ("Daytona Beach", "FL"), ("Kissimmee", "FL"),
    # Georgia & Southeast
    ("Atlanta", "GA"), ("Savannah", "GA"), ("Marietta", "GA"), ("Alpharetta", "GA"), ("Roswell", "GA"),
    ("Athens", "GA"), ("Augusta", "GA"), ("Macon", "GA"), ("Columbus", "GA"), ("Duluth", "GA"),
    ("Birmingham", "AL"), ("Huntsville", "AL"), ("Mobile", "AL"), ("Montgomery", "AL"), ("Tuscaloosa", "AL"),
    ("Jackson", "MS"), ("Gulfport", "MS"), ("Southaven", "MS"), ("Hattiesburg", "MS"),
    # North & South Carolina
    ("Charlotte", "NC"), ("Raleigh", "NC"), ("Greensboro", "NC"), ("Durham", "NC"), ("Winston-Salem", "NC"),
    ("Cary", "NC"), ("Asheville", "NC"), ("Wilmington", "NC"), ("High Point", "NC"), ("Concord", "NC"),
    ("Columbia", "SC"), ("Charleston", "SC"), ("Greenville", "SC"), ("Mount Pleasant", "SC"), ("Rock Hill", "SC"),
    ("Spartanburg", "SC"), ("Summerville", "SC"), ("Myrtle Beach", "SC"), ("Lexington", "SC"),
    # Tennessee & Kentucky
    ("Nashville", "TN"), ("Memphis", "TN"), ("Knoxville", "TN"), ("Chattanooga", "TN"), ("Murfreesboro", "TN"),
    ("Clarksville", "TN"), ("Franklin", "TN"), ("Hendersonville", "TN"), ("Johnson City", "TN"),
    ("Louisville", "KY"), ("Lexington", "KY"), ("Bowling Green", "KY"), ("Owensboro", "KY"), ("Covington", "KY"),
    # Midwest (Freeze / thaw / basement flooding)
    ("Indianapolis", "IN"), ("Fort Wayne", "IN"), ("South Bend", "IN"), ("Evansville", "IN"), ("Carmel", "IN"),
    ("Columbus", "OH"), ("Cincinnati", "OH"), ("Cleveland", "OH"), ("Toledo", "OH"), ("Akron", "OH"), ("Dayton", "OH"), ("Canton", "OH"),
    ("Detroit", "MI"), ("Grand Rapids", "MI"), ("Warren", "MI"), ("Sterling Heights", "MI"), ("Ann Arbor", "MI"), ("Lansing", "MI"),
    ("Chicago", "IL"), ("Aurora", "IL"), ("Naperville", "IL"), ("Joliet", "IL"), ("Rockford", "IL"), ("Peoria", "IL"),
    ("Milwaukee", "WI"), ("Madison", "WI"), ("Green Bay", "WI"), ("Kenosha", "WI"), ("Appleton", "WI"), ("Waukesha", "WI"),
    ("Minneapolis", "MN"), ("St. Paul", "MN"), ("Rochester", "MN"), ("Bloomington", "MN"), ("Duluth", "MN"),
    ("St. Louis", "MO"), ("Kansas City", "MO"), ("Springfield", "MO"), ("Columbia", "MO"), ("Independence", "MO"),
    ("Des Moines", "IA"), ("Cedar Rapids", "IA"), ("Davenport", "IA"), ("Sioux City", "IA"),
    ("Omaha", "NE"), ("Lincoln", "NE"), ("Wichita", "KS"), ("Overland Park", "KS"), ("Olathe", "KS"), ("Topeka", "KS"),
    # Southwest & Mountain
    ("Phoenix", "AZ"), ("Mesa", "AZ"), ("Chandler", "AZ"), ("Scottsdale", "AZ"), ("Gilbert", "AZ"), ("Glendale", "AZ"), ("Tucson", "AZ"), ("Peoria", "AZ"),
    ("Denver", "CO"), ("Colorado Springs", "CO"), ("Aurora", "CO"), ("Fort Collins", "CO"), ("Lakewood", "CO"), ("Boulder", "CO"),
    ("Salt Lake City", "UT"), ("West Valley City", "UT"), ("Provo", "UT"), ("Orem", "UT"), ("Ogden", "UT"), ("St. George", "UT"),
    ("Las Vegas", "NV"), ("Henderson", "NV"), ("Reno", "NV"), ("Sparks", "NV"),
    ("Albuquerque", "NM"), ("Las Cruces", "NM"), ("Rio Rancho", "NM"), ("Santa Fe", "NM"),
    ("Boise", "ID"), ("Meridian", "ID"), ("Nampa", "ID"), ("Idaho Falls", "ID"),
    # South Central & Plains
    ("Oklahoma City", "OK"), ("Tulsa", "OK"), ("Norman", "OK"), ("Broken Arrow", "OK"), ("Edmond", "OK"),
    ("Little Rock", "AR"), ("Fort Smith", "AR"), ("Fayetteville", "AR"), ("Springdale", "AR"), ("Jonesboro", "AR"),
    ("New Orleans", "LA"), ("Baton Rouge", "LA"), ("Shreveport", "LA"), ("Lafayette", "LA"), ("Lake Charles", "LA"),
    # Pacific Northwest & West Coast
    ("Seattle", "WA"), ("Tacoma", "WA"), ("Spokane", "WA"), ("Vancouver", "WA"), ("Bellevue", "WA"), ("Everett", "WA"),
    ("Portland", "OR"), ("Eugene", "OR"), ("Salem", "OR"), ("Gresham", "OR"), ("Hillsboro", "OR"), ("Bend", "OR"),
    ("Sacramento", "CA"), ("Fresno", "CA"), ("Bakersfield", "CA"), ("San Diego", "CA"), ("San Jose", "CA"), ("Riverside", "CA"), ("Stockton", "CA"), ("Modesto", "CA"),
    # Mid-Atlantic & Northeast
    ("Pittsburgh", "PA"), ("Philadelphia", "PA"), ("Allentown", "PA"), ("Erie", "PA"), ("Reading", "PA"), ("Scranton", "PA"),
    ("Baltimore", "MD"), ("Frederick", "MD"), ("Rockville", "MD"), ("Gaithersburg", "MD"),
    ("Richmond", "VA"), ("Virginia Beach", "VA"), ("Norfolk", "VA"), ("Chesapeake", "VA"), ("Newport News", "VA"), ("Alexandria", "VA"),
    ("Boston", "MA"), ("Worcester", "MA"), ("Springfield", "MA"), ("Providence", "RI"), ("Hartford", "CT"), ("New Haven", "CT"), ("Bridgeport", "CT"),
    # Northern Plains & Northern Rockies
    ("Sioux Falls", "SD"), ("Rapid City", "SD"), ("Fargo", "ND"), ("Bismarck", "ND"),
    ("Billings", "MT"), ("Missoula", "MT"), ("Bozeman", "MT"), ("Cheyenne", "WY"), ("Casper", "WY"),
    # Northeast, Mid-Atlantic & Additional Tier-2 Suburbs
    ("Newark", "NJ"), ("Jersey City", "NJ"), ("Cherry Hill", "NJ"), ("Edison", "NJ"), ("Toms River", "NJ"),
    ("White Plains", "NY"), ("Syracuse", "NY"), ("Albany", "NY"), ("Buffalo", "NY"), ("Rochester", "NY"),
    ("Stamford", "CT"), ("Norwalk", "CT"), ("Manchester", "NH"), ("Portland", "ME"), ("Burlington", "VT"),
    ("Wilmington", "DE"), ("Roanoke", "VA"), ("Charlottesville", "VA"), ("Fredericksburg", "VA"),
    ("Charleston", "WV"), ("Morgantown", "WV"), ("Lancaster", "PA"), ("Harrisburg", "PA"), ("York", "PA"),
    ("Asheboro", "NC"), ("Fayetteville", "NC"), ("Greenville", "NC"), ("Jacksonville", "NC"),
    ("Macon", "GA"), ("Valdosta", "GA"), ("Warner Robins", "GA"), ("Statesboro", "GA"),
    ("Ocala", "FL"), ("Melbourne", "FL"), ("St. Augustine", "FL"), ("Destin", "FL"), ("Panama City", "FL"),
    ("Katy", "TX"), ("Sugar Land", "TX"), ("The Woodlands", "TX"), ("Round Rock", "TX"), ("New Braunfels", "TX"),
    ("College Station", "TX"), ("Midland", "TX"), ("Odessa", "TX"), ("Abilene", "TX"), ("San Angelo", "TX"),
    ("Pueblo", "CO"), ("Grand Junction", "CO"), ("Greeley", "CO"), ("Longmont", "CO"),
    ("Flagstaff", "AZ"), ("Yuma", "AZ"), ("Prescott", "AZ"), ("Chandler", "AZ"),
    # Fresh Wave — High-Value US Suburbs & Secondary Metros
    ("Richardson", "TX"), ("Carrollton", "TX"), ("Lewisville", "TX"), ("Allen", "TX"), ("Pearland", "TX"),
    ("League City", "TX"), ("Pasadena", "TX"), ("Midlothian", "TX"), ("Mansfield", "TX"), ("Conroe", "TX"),
    ("Spring", "TX"), ("Temple", "TX"), ("Killeen", "TX"), ("Bryan", "TX"), ("Victoria", "TX"),
    ("Brandon", "FL"), ("Palm Bay", "FL"), ("Palm Coast", "FL"), ("Spring Hill", "FL"), ("Winter Haven", "FL"),
    ("Sanford", "FL"), ("Boca Raton", "FL"), ("Deerfield Beach", "FL"), ("Coral Springs", "FL"), ("Pompano Beach", "FL"),
    ("Boynton Beach", "FL"), ("West Palm Beach", "FL"), ("Fort Pierce", "FL"), ("Vero Beach", "FL"), ("Stuart", "FL"),
    ("Kennesaw", "GA"), ("Smyrna", "GA"), ("Lawrenceville", "GA"), ("Peachtree City", "GA"), ("Newnan", "GA"),
    ("Gainesville", "GA"), ("Rome", "GA"), ("Dalton", "GA"), ("Brunswick", "GA"), ("Johns Creek", "GA"),
    ("Gastonia", "NC"), ("Huntersville", "NC"), ("Mooresville", "NC"), ("Apex", "NC"), ("Wake Forest", "NC"),
    ("Hickory", "NC"), ("Burlington", "NC"), ("Chapel Hill", "NC"), ("Goldsboro", "NC"), ("Rocky Mount", "NC"),
    ("Anderson", "SC"), ("Florence", "SC"), ("Aiken", "SC"), ("Bluffton", "SC"), ("Hilton Head Island", "SC"),
    ("Brentwood", "TN"), ("Smyrna", "TN"), ("Gallatin", "TN"), ("Lebanon", "TN"), ("Cookeville", "TN"),
    ("Jackson", "TN"), ("Kingsport", "TN"), ("Cleveland", "TN"), ("Bartlett", "TN"), ("Collierville", "TN"),
    ("Tuscaloosa", "AL"), ("Hoover", "AL"), ("Dothan", "AL"), ("Auburn", "AL"), ("Madison", "AL"),
    ("Decatur", "AL"), ("Florence", "AL"), ("Biloxi", "MS"), ("Tupelo", "MS"), ("Meridian", "MS"),
    ("Fishers", "IN"), ("Noblesville", "IN"), ("Greenwood", "IN"), ("Bloomington", "IN"), ("Lafayette", "IN"),
    ("Kokomo", "IN"), ("Terre Haute", "IN"), ("Elkhart", "IN"), ("Muncie", "IN"), ("Valparaiso", "IN"),
    ("Dublin", "OH"), ("Westerville", "OH"), ("Grove City", "OH"), ("Mason", "OH"), ("West Chester", "OH"),
    ("Hamilton", "OH"), ("Kettering", "OH"), ("Springfield", "OH"), ("Youngstown", "OH"), ("Mansfield", "OH"),
    ("Troy", "MI"), ("Livonia", "MI"), ("Dearborn", "MI"), ("Canton", "MI"), ("Novi", "MI"),
    ("Royal Oak", "MI"), ("Kalamazoo", "MI"), ("Saginaw", "MI"), ("Traverse City", "MI"), ("Holland", "MI"),
    ("Schaumburg", "IL"), ("Arlington Heights", "IL"), ("Evanston", "IL"), ("Elgin", "IL"), ("Bloomington", "IL"),
    ("Champaign", "IL"), ("Springfield", "IL"), ("Decatur", "IL"), ("Tinley Park", "IL"), ("Oak Lawn", "IL"),
    ("Eau Claire", "WI"), ("La Crosse", "WI"), ("Oshkosh", "WI"), ("Janesville", "WI"), ("Racine", "WI"),
    ("Sheboygan", "WI"), ("Fond du Lac", "WI"), ("Brookfield", "WI"), ("West Bend", "WI"), ("Wausau", "WI"),
    ("Eagan", "MN"), ("Eden Prairie", "MN"), ("Plymouth", "MN"), ("Maple Grove", "MN"), ("Woodbury", "MN"),
    ("St. Cloud", "MN"), ("Mankato", "MN"), ("Burnsville", "MN"), ("Lakeville", "MN"), ("Blaine", "MN"),
    ("O'Fallon", "MO"), ("St. Charles", "MO"), ("Lee's Summit", "MO"), ("Blue Springs", "MO"), ("Joplin", "MO"),
    ("St. Joseph", "MO"), ("Cape Girardeau", "MO"), ("Chesterfield", "MO"), ("Jefferson City", "MO"), ("Wentzville", "MO"),
    ("Iowa City", "IA"), ("Waterloo", "IA"), ("Ames", "IA"), ("West Des Moines", "IA"), ("Ankeny", "IA"),
    ("Dubuque", "IA"), ("Council Bluffs", "IA"), ("Lawrence", "KS"), ("Shawnee", "KS"), ("Manhattan", "KS"),
    ("Surprise", "AZ"), ("Goodyear", "AZ"), ("Avondale", "AZ"), ("Buckeye", "AZ"), ("Casa Grande", "AZ"),
    ("Lake Havasu City", "AZ"), ("Kingman", "AZ"), ("Sierra Vista", "AZ"), ("Marana", "AZ"), ("Oro Valley", "AZ"),
    ("Thornton", "CO"), ("Westminster", "CO"), ("Arvada", "CO"), ("Centennial", "CO"), ("Littleton", "CO"),
    ("Broomfield", "CO"), ("Loveland", "CO"), ("Parker", "CO"), ("Castle Rock", "CO"), ("Brighton", "CO"),
    ("Sandy", "UT"), ("South Jordan", "UT"), ("Lehi", "UT"), ("Draper", "UT"), ("Layton", "UT"),
    ("Logan", "UT"), ("Murray", "UT"), ("Taylorsville", "UT"), ("Bountiful", "UT"), ("Spanish Fork", "UT"),
    ("North Las Vegas", "NV"), ("Summerlin", "NV"), ("Carson City", "NV"), ("Elko", "NV"), ("Pahrump", "NV"),
    ("Broken Arrow", "OK"), ("Moore", "OK"), ("Midwest City", "OK"), ("Stillwater", "OK"), ("Enid", "OK"),
    ("Lawton", "OK"), ("Bartlesville", "OK"), ("Conway", "AR"), ("Bentonville", "AR"), ("Rogers", "AR"),
    ("Hot Springs", "AR"), ("Texarkana", "AR"), ("Mandeville", "LA"), ("Covington", "LA"), ("Slidell", "LA"),
    ("Houma", "LA"), ("Monroe", "LA"), ("Alexandria", "LA"), ("Hammond", "LA"), ("Bossier City", "LA"),
    ("Renton", "WA"), ("Kent", "WA"), ("Federal Way", "WA"), ("Kirkland", "WA"), ("Redmond", "WA"),
    ("Olympia", "WA"), ("Lacey", "WA"), ("Bellingham", "WA"), ("Kennewick", "WA"), ("Yakima", "WA"),
    ("Beaverton", "OR"), ("Tigard", "OR"), ("Lake Oswego", "OR"), ("Medford", "OR"), ("Grants Pass", "OR"),
    ("Corvallis", "OR"), ("Springfield", "OR"), ("Roseville", "CA"), ("Folsom", "CA"), ("Elk Grove", "CA"),
    ("Chico", "CA"), ("Redding", "CA"), ("Clovis", "CA"), ("Visalia", "CA"), ("Bakersfield", "CA"),
    ("Temecula", "CA"), ("Murrieta", "CA"), ("Corona", "CA"), ("Ontario", "CA"), ("Rancho Cucamonga", "CA"),
    ("San Marcos", "CA"), ("Escondido", "CA"), ("Oceanside", "CA"), ("Chula Vista", "CA"), ("Santa Rosa", "CA"),
    ("Cranberry Township", "PA"), ("Monroeville", "PA"), ("State College", "PA"), ("Bethlehem", "PA"), ("West Chester", "PA"),
    ("King of Prussia", "PA"), ("Mechanicsburg", "PA"), ("Carlisle", "PA"), ("Chambersburg", "PA"), ("Williamsport", "PA"),
    ("Columbia", "MD"), ("Ellicott City", "MD"), ("Towson", "MD"), ("Silver Spring", "MD"), ("Bethesda", "MD"),
    ("Annapolis", "MD"), ("Waldorf", "MD"), ("Hagerstown", "MD"), ("Salisbury", "MD"), ("Bowie", "MD"),
    ("Leesburg", "VA"), ("Manassas", "VA"), ("Woodbridge", "VA"), ("Reston", "VA"), ("Fairfax", "VA"),
    ("Ashburn", "VA"), ("Williamsburg", "VA"), ("Lynchburg", "VA"), ("Harrisonburg", "VA"), ("Suffolk", "VA"),
    ("Morristown", "NJ"), ("Paramus", "NJ"), ("Wayne", "NJ"), ("Brick", "NJ"), ("Freehold", "NJ"),
    ("Mount Laurel", "NJ"), ("Princeton", "NJ"), ("Woodbridge", "NJ"), ("Somerset", "NJ"), ("Clifton", "NJ"),
    ("Poughkeepsie", "NY"), ("Binghamton", "NY"), ("Utica", "NY"), ("Ithaca", "NY"), ("Saratoga Springs", "NY"),
    ("Amherst", "NY"), ("Tonawanda", "NY"), ("Hicksville", "NY"), ("Huntington", "NY"), ("Hauppauge", "NY"),
    ("Danbury", "CT"), ("Waterbury", "CT"), ("West Hartford", "CT"), ("Middletown", "CT"), ("Milford", "CT"),
    ("Warwick", "RI"), ("Cranston", "RI"), ("Nashua", "NH"), ("Concord", "NH"), ("Portsmouth", "NH"),
    ("Bangor", "ME"), ("Lewiston", "ME"), ("Newark", "DE"), ("Dover", "DE"), ("Martinsburg", "WV"),
]

NON_US_TLDS = (
    '.in', '.uk', '.pk', '.bd', '.ng', '.ru', '.cn', '.de', '.fr', '.au', '.br', '.ph', '.za', '.vn', '.id'
)

PLACEHOLDER_EMAILS = {
    'you@email.com', 'jane@email.com', 'john@email.com', 'test@test.com',
    'user@domain.com', 'info@example.com', 'contact@example.com',
    'email@website.com', 'mymail@mailservice.com', 'name@company.com',
    'info@yourdomain.com', 'admin@yoursite.com', 'mail@domain.com',
}

BLOCKED_EMAIL_DOMAINS = {
    'email.com', 'example.com', 'example.org', 'domain.com', 'yourdomain.com',
    'yourdomainname.com', 'yoursite.com', 'mysite.com', 'company.com', 'website.com',
    'mailservice.com', 'sample.com', 'placeholder.com', 'sentry.io', 'wixpress.com',
    'wix.com', 'wixsite.com', 'squarespace.com', 'wordpress.org', 'wordpress.com',
    'wpengine.com', 'webflow.com', 'cloudflare.com', 'godaddy.com', 'godaddysites.com',
    'a8c.in', 'a8c.com', 'automattic.com', 'mailinator.com', 'tempmail.com',
    'firstpost.com', 'ndtv.com', 'timesofindia.com', 'hindustantimes.com', 'livemint.com',
    'forbes.com', 'bloomberg.com', 'cnn.com', 'reuters.com', 'apnews.com', 'bbc.com',
}

from scrapers.lead_discovery import (
    POISON_SERP_HOSTS,
    filter_clean_serp_rows as _filter_clean_serp_rows,
    is_poisoned_serp_batch as _is_poisoned_serp_batch,
    is_poisoned_url as _is_poisoned_host,
    sanitize_website_url as _sanitize_website_url,
)

FRANCHISE_SKIP_TERMS = (
    "servpro", "puroclean", "paul davis", "servicemaster", "roto-rooter",
    "911 restoration", "belfor", "1-800-water", "1-800boardup", "1800boardup", "boardup",
    "rainbow international", "drymedic", "steamatic", "alacrity", "restoration 1",
    "all dry", "alldry", "z plumberz", "zplumberz", "better business bureau", "website program", "bio-one", "bio one",
)


def _root_domain(host: str) -> str:
    h = (host or "").lower().strip().removeprefix("www.")
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return h


def _ddg_search(query: str, max_results: int = 30) -> List[Dict[str, Any]]:
    """Queries Yahoo (via DDGS then direct Yahoo HTML /RU= extractor), strictly filtering ad/relative and poisoned Wiki results."""
    from urllib.parse import quote_plus, unquote_plus

    collected: List[Dict[str, Any]] = []
    for _backend in ("auto", "yahoo", "google"):
        if len(collected) >= max_results:
            break
        try:
            with DDGS(timeout=6) as ddg:
                try:
                    raw = list(ddg.text(query, region="us-en", backend=_backend, max_results=max_results))
                except TypeError:
                    raw = list(ddg.text(query, backend=_backend, max_results=max_results))
                organic = [
                    r for r in (raw or [])
                    if not any(ad in str(r.get("href") or "").lower() for ad in ("bing.com/aclick", "googleadservices.com"))
                ]
                if organic and not _is_poisoned_serp_batch(organic):
                    for r_clean in _filter_clean_serp_rows(organic):
                        if r_clean.get("href") not in {c.get("href") for c in collected}:
                            collected.append(r_clean)
        except Exception:
            continue
        if len(collected) >= 6:
            break

    if len(collected) >= 6:
        return collected[:max_results]

    # Reliable direct Yahoo organic HTML fallback (avoids ddgs /go/v1/ stubs on disabled backends)
    try:
        import ddgs.http_client as _hc
        cl = _hc.HttpClient()
        raw_direct: List[Dict[str, Any]] = []
        seen_direct = {x.get("href") for x in collected}
        us_headers = {
            "Accept-Language": "en-US,en;q=0.9",
        }
        for offset in (1, 11):
            if len(collected) + len(raw_direct) >= max_results:
                break
            url = f"https://search.yahoo.com/search?p={quote_plus(query)}&b={offset}&vc=us&vl=lang_en&ei=UTF-8"
            try:
                resp = cl.get(url, headers=us_headers)
            except TypeError:
                resp = cl.get(url)
            if getattr(resp, "status_code", 0) != 200 or not getattr(resp, "text", ""):
                break
            soup = BeautifulSoup(resp.text, "html.parser")
            found_page = 0
            for blk in soup.select("div.algo, div.relsrch"):
                a = blk.select_one("div.compTitle h3 a, h3 a, a")
                if not a:
                    continue
                href = (a.get("href") or "").strip()
                if "/RU=" in href:
                    href = unquote_plus(href.split("/RU=", 1)[1].split("/RK=", 1)[0].split("/RS=", 1)[0])
                href = _sanitize_website_url(href)
                hl = href.lower()
                if not hl.startswith(("http://", "https://")):
                    continue
                if any(bad in hl for bad in ("yahoo.com", "bing.com/aclick", "googleadservices.com")):
                    continue
                if href in seen_direct:
                    continue
                seen_direct.add(href)
                span_title = blk.select_one("div.compTitle h3 a span, h3.title a")
                title_txt = (span_title or a).get_text(" ", strip=True)
                if " http" in title_txt:
                    title_txt = title_txt.split(" http", 1)[1].split(" ", 1)[-1].strip() or title_txt
                snip_el = blk.select_one("div.compText")
                body_txt = snip_el.get_text(" ", strip=True) if snip_el else ""
                raw_direct.append({"title": title_txt, "href": href, "body": body_txt})
                found_page += 1
            if found_page < 3:
                break
        if raw_direct and not _is_poisoned_serp_batch(raw_direct):
            collected.extend(_filter_clean_serp_rows(raw_direct))
    except Exception:
        pass

    return [] if _is_poisoned_serp_batch(collected) else collected[:max_results]


async def search_google_maps_contractors(
    metro_queries: List[Dict[str, str]],
    existing_domains: Optional[Set[str]] = None,
    max_total: int = 24,
    timeout_sec: float = 28.0,
    allow_global_tlds: bool = False,
    require_water_icp: bool = True,
) -> List[Dict[str, Any]]:
    """
    Free headless Playwright Google Maps card extractor sharing ONE browser session.
    Returns structured independent contractor candidates with verified websites and card metadata.
    """
    if not metro_queries:
        return []
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return []

    from urllib.parse import quote_plus
    import time as _time

    blocked_doms = set(existing_domains or ())
    seen_doms = set()
    candidates: List[Dict[str, Any]] = []
    deadline = _time.monotonic() + max(10.0, float(timeout_sec))

    phone_re = re.compile(r'(\+?1?[-.\s]?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4})')
    rating_re = re.compile(r'\b([0-5]\.[0-9])\b')
    reviews_re = re.compile(r'\(([0-9,]{1,5})\)')

    browser = None
    context = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            context = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            page = await context.new_page()

            for item in metro_queries[:8]:
                if len(candidates) >= max_total or _time.monotonic() >= deadline - 3.0:
                    break
                q = (item.get("query") or "").strip()
                if not q:
                    continue
                city = (item.get("city") or "").strip()
                state = (item.get("state") or "").strip()
                full_loc = (item.get("full_loc") or f"{city}, {state}".strip(", ")).strip()

                try:
                    url = f"https://www.google.com/maps/search/{quote_plus(q)}?hl=en"
                    await page.goto(url, wait_until="domcontentloaded", timeout=12000)
                    await page.wait_for_timeout(1500)
                    if "sorry/index" in (page.url or "").lower():
                        print("[LeadReplenisher] Google Maps rate-limit notice; skipping remainder cleanly.")
                        break

                    feed = await page.query_selector('div[role="feed"]')
                    if feed:
                        for _ in range(10):
                            if _time.monotonic() >= deadline - 2.0:
                                break
                            await feed.evaluate("(el) => { el.scrollBy(0, el.scrollHeight); }")
                            await page.wait_for_timeout(450)

                    cards_data = await page.evaluate("""() => {
                        const out = [];
                        const cards = document.querySelectorAll('div.Nv2PK');
                        for (let i = 0; i < Math.min(cards.length, 72); i++) {
                            const c = cards[i];
                            const web = c.querySelector("a[data-value='Website']");
                            const nameEl = c.querySelector('a.hfpxzc') || c.querySelector('div.qBF1Pd');
                            const name = nameEl ? (nameEl.getAttribute('aria-label') || nameEl.innerText || '') : '';
                            out.push({
                                href: web ? (web.getAttribute('href') || '') : '',
                                name: name.trim(),
                                text: (c.innerText || '').trim()
                            });
                        }
                        return out;
                    }""")
                    for card in cards_data:
                        if len(candidates) >= max_total:
                            break
                        clean_href = _sanitize_website_url(card.get("href") or "")
                        if not clean_href.startswith(("http://", "https://")):
                            continue
                        if _is_poisoned_host(clean_href) or is_blocked_candidate_url(clean_href):
                            continue

                        dom = urlparse(clean_href).netloc.lower().removeprefix("www.")
                        if not dom or dom in blocked_doms or dom in seen_doms or ((not allow_global_tlds) and dom.endswith(NON_US_TLDS)):
                            continue

                        clean_name = _clean_brand((card.get("name") or "").strip(), dom.split(".")[0])
                        if len(clean_name) < 3 or _is_generic_brand(clean_name):
                            continue
                        name_low = clean_name.lower()
                        if require_water_icp and any(fr in name_low for fr in FRANCHISE_SKIP_TERMS):
                            continue

                        card_txt = card.get("text") or ""
                        pm = phone_re.search(card_txt)
                        rm = rating_re.search(card_txt)
                        rvm = reviews_re.search(card_txt)

                        seen_doms.add(dom)
                        candidates.append({
                            "company_name": clean_name,
                            "website": clean_href,
                            "domain": dom,
                            "city": city,
                            "state": state,
                            "location": full_loc,
                            "phone": pm.group(1).strip() if pm else "",
                            "rating": float(rm.group(1)) if rm else 0.0,
                            "review_count": int(rvm.group(1).replace(",", "")) if rvm else 0,
                            "source": "google_maps",
                        })
                except Exception as e:
                    print(f"[LeadReplenisher] Maps metro notice ({full_loc}): {e}")
                    continue
    except Exception as e:
        print(f"[LeadReplenisher] Maps Playwright notice: {e}")
    finally:
        if context is not None:
            try:
                await asyncio.wait_for(context.close(), timeout=3.0)
            except Exception:
                pass
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), timeout=3.0)
            except Exception:
                pass

    return candidates


async def search_bbb_contractors(
    niche: str,
    city: str,
    state: str,
    existing_domains: Optional[Set[str]] = None,
    limit: int = 8,
    timeout_sec: float = 14.0,
    require_trade_match: bool = True,
) -> List[Dict[str, Any]]:
    """
    Free BBB API lookup with strict HTML location/phone verification before accepting guessed domains.
    Zero false-positive domain matches: requires BBB phone 7-digit suffix OR (city AND state) in live HTML.
    """
    if not city:
        return []
    from urllib.parse import quote_plus

    loc_str = f"{city}, {state}".strip(", ")
    api_url = f"https://www.bbb.org/api/search?find_text={quote_plus(niche)}&find_loc={quote_plus(loc_str)}&page=1"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": "https://www.bbb.org/",
    }

    listings: List[Dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True, headers=headers) as client:
            resp = await client.get(api_url)
            if resp.status_code != 200:
                return []
            payload = resp.json()
            listings = payload.get("results") or []
    except Exception:
        return []

    blocked_doms = set(existing_domains or ())
    probe_targets = []
    for item in listings:
        biz = re.sub(r"<[^>]+>", "", (item.get("businessName") or "")).strip()
        if len(biz) < 3 or _is_generic_brand(biz):
            continue
        biz_low = biz.lower()
        if any(fr in biz_low for fr in FRANCHISE_SKIP_TERMS) and require_trade_match:
            continue
        b_city = (item.get("city") or city).strip()
        b_state = (item.get("state") or state).strip()
        if state and b_state and b_state.upper() != state.upper():
            continue
        phones = item.get("phone") or []
        phone_val = phones[0] if isinstance(phones, list) and phones else (phones if isinstance(phones, str) else "")

        base_slug = re.sub(r"\b(llc|inc|corp|co|ltd|company|services|service)\b", "", biz_low)
        slug_primary = re.sub(r"[^a-z0-9]", "", biz_low)
        slug_short = re.sub(r"[^a-z0-9]", "", base_slug)
        slugs = []
        for s in (slug_primary, slug_short):
            if 5 <= len(s) <= 32 and s not in slugs:
                slugs.append(s)
        if not slugs:
            continue
        probe_targets.append((biz, b_city, b_state, phone_val, slugs[:2]))
        if len(probe_targets) >= 10:
            break

    if not probe_targets:
        return []

    sem = asyncio.Semaphore(5)
    found: List[Dict[str, Any]] = []
    seen_doms = set()

    async def _probe_entry(entry, client: httpx.AsyncClient):
        biz, b_city, b_state, phone_val, slugs = entry
        phone_digits = re.sub(r"\D", "", phone_val or "")[-7:]
        city_low = b_city.lower()
        state_low = b_state.lower()
        trade_kws = ("water", "restoration", "flood", "mold", "plumb", "damage", "repair", "emergency")
        async with sem:
            for sl in slugs:
                cand_dom = f"{sl}.com"
                if cand_dom in blocked_doms or cand_dom in seen_doms:
                    continue
                try:
                    r = await client.get(f"https://{cand_dom}/")
                    if r.status_code != 200 or not r.text:
                        continue
                    final_host = urlparse(str(r.url)).netloc.lower().removeprefix("www.")
                    if not final_host or _is_poisoned_host(str(r.url)) or is_blocked_candidate_url(str(r.url)):
                        continue
                    if final_host in blocked_doms or final_host in seen_doms:
                        continue
                    html_low = r.text[:40000].lower()
                    digits_only = re.sub(r"\D", "", r.text[:40000])
                    matched_phone = bool(len(phone_digits) == 7 and phone_digits in digits_only)
                    matched_geo = bool(city_low and state_low and city_low in html_low and re.search(rf"\b{re.escape(state_low)}\b", html_low))
                    matched_trade = (any(k in html_low for k in trade_kws) if require_trade_match else True)
                    if (matched_phone or (matched_geo and matched_trade)):
                        seen_doms.add(final_host)
                        return {
                            "company_name": _clean_brand(biz, sl),
                            "website": _sanitize_website_url(str(r.url)),
                            "domain": final_host,
                            "city": b_city,
                            "state": b_state,
                            "location": f"{b_city}, {b_state}".strip(", "),
                            "phone": phone_val,
                            "source": "bbb_verified",
                        }
                except Exception:
                    continue
        return None

    try:
        async with httpx.AsyncClient(timeout=4.0, follow_redirects=True, headers={"User-Agent": headers["User-Agent"]}) as shared_client:
            probed = await asyncio.wait_for(
                asyncio.gather(*[_probe_entry(e, shared_client) for e in probe_targets], return_exceptions=True),
                timeout=timeout_sec,
            )
            for res in probed:
                if isinstance(res, dict) and res.get("domain"):
                    found.append(res)
                    if len(found) >= limit:
                        break
    except Exception:
        pass

    return found


DOORWAY_EXACT_TOKENS = (
    "moldremoval", "moldexperts", "moldguys", "waterdamagepros", "remediationpros",
    "moldremediation", "rapidrestoration", "flood-cleanup", "floodcleanup",
    "watercleanup", "water-cleanup", "waterdamage", "floodrestoration",
    "damagecleanup", "disasterrestoration", "puremaintenance", "frenchdrain",
    "notyouraverage", "restorelocal", "repairnearme", "plumbingnearme",
    "plumbernearme", "expressplumber", "247plumber", "plumbers911",
    "firstcallplumbing", "waterdamagecall", "waterdamagea", "restorationpros",
    "sumppump", "sump-pump", "waterextraction", "sewagecleanup",
)
DOORWAY_URL_PATH_FRAGMENTS = (
    "/location/", "/locations/", "/lp-", "/lp/", "/landing/", "/city/",
    "/cities/", "/near-me/", "/service-area/", "/services/flooded-basement",
    "/burst-pipe", "/flooded-basement", "/burst-pipes",
    "/water-mitigation-", "/mold-remediation-", "/water-damage-restoration-",
)


_DOORWAY_PERSONA_TRADE_RE = re.compile(
    r"^[a-z]{3,16}(?:water|flood|mold|plumb)(?:pros|rescue|recovery|relief|restore|restoration|experts|friendswood|damage[a-z]*)$"
)


def is_doorway_slug_str(slug: str) -> bool:
    s = (slug or "").lower().strip()
    if not s:
        return False
    if any(tok in s for tok in DOORWAY_EXACT_TOKENS):
        return True
    if _DOORWAY_PERSONA_TRADE_RE.match(s):
        return True
    if len(s) >= 20 and re.search(
        r"(?:waterrestoration|waterdamage|floodrestoration|floodcleanup|moldremoval|moldremediation|watermitigation|sewagecleanup|waterdamagerepair)",
        s,
    ):
        return True
    kw_hits = sum(1 for kw in ("water", "damage", "flood", "restoration", "cleanup", "plumbing", "pro", "service", "mold", "removal", "remediation", "mitigation", "repair", "waterproof", "experts", "rapid", "drain", "sump", "pump") if kw in s)
    return (len(s) >= 16 and kw_hits >= 2 and any(k in s for k in ("nearme", "local", "pros", "experts", "repair", "cleanup", "removal"))) or (len(s) >= 18 and kw_hits >= 3)


DIRECTORY_AND_SOCIAL_DOMAINS = (
    'yelp.com', 'angi.com', 'thumbtack.com', 'bbb.org', 'homeadvisor', 'yellowpages', 'bing.com',
    'google.com', 'googleadservices.com', 'facebook.com', 'linkedin.com', 'instagram.com',
    'x.com', 'twitter.com', 'tiktok.com', 'skool.com', 'reddit.com', 'quora.com', 'youtube.com',
    'mapquest.com', 'expertise.com', 'porch.com', 'nextdoor.com', 'indeed.com',
    'bark.com', 'houzz.com', 'chamberofcommerce', 'trustpilot', 'hotfrog', 'brownbook', 'cylex',
    'merchantcircle', 'citysearch', 'foursquare', 'mapcarta', 'threebestrated', 'bestprosintown',
    'bizapedia', 'dnb.com', 'opencorporates', 'zoominfo', 'apollo.io', 'manta.com', 'kompass',
    'forbes.com', 'nerdwallet', 'birdeye', 'upcity', 'clutch.co', 'superpages',
)


def is_blocked_candidate_url(
    href: str,
    allow_global_orgs: bool = False,
    is_restoration: Optional[bool] = None,
) -> bool:
    href_low = (href or "").lower()
    if not href_low:
        return True
    eff_restoration = (not allow_global_orgs) if is_restoration is None else bool(is_restoration)
    if eff_restoration:
        if any(b in href_low for b in BLOCKED_DOMAINS):
            return True
        if any(fr in href_low for fr in FRANCHISE_SKIP_TERMS):
            return True
    else:
        if any(b in href_low for b in DIRECTORY_AND_SOCIAL_DOMAINS):
            return True
    parsed = urlparse(href)
    url_path = (parsed.path or "").lower()
    if eff_restoration and any(p in url_path for p in DOORWAY_URL_PATH_FRAGMENTS):
        return True
    if url_path.count("/") > 4:
        return True
    if any(pub in f"{href_low}" for pub in ("public_works", "wastewater", "sanitary_sewer", "municipality", "cityof")):
        return True
    if "?" in href_low and any(tok in href_low for tok in ("city=", "state=", "zip=", "find=")):
        return True
    dom = href_low.replace("https://", "").replace("http://", "").split("/")[0].removeprefix("www.")
    if not dom or dom.endswith((".gov", ".mil")):
        return True
    if (not allow_global_orgs) and eff_restoration and dom.endswith((".org", ".edu")):
        return True
    if (not eff_restoration) or allow_global_orgs:
        return False
    return is_doorway_slug_str(dom.split(".", 1)[0])


def is_clean_lead_email(
    email: str,
    website_domain: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> bool:
    """Rejects placeholder, template, spam-trap, and off-domain emails with mode-aware career/global support."""
    eff_restoration = (not allow_career_roles and not allow_global_tlds) if is_restoration is None else bool(is_restoration)
    el = (email or "").lower().strip().rstrip(".,;:!?")
    if not el or len(el) > 80 or "@" not in el or "%" in el or any(c.isspace() for c in el):
        return False
    if any(el.endswith(ext) for ext in ('.png', '.jpg', '.jpeg', '.svg', '.webp', '.gif', '.css', '.js', '.pdf', '.avif', '.woff', '.woff2', '.ttf', '.eot', '.ico', '.json', '.xml', '.php', '.html', '.mjs', '.ts', '.map')):
        return False
    local_part = el.split("@", 1)[0]
    if re.match(r"^(?:nfo|nfos|conact|contac|contat|ofice|suport|serivce|servce|admn|malto|hllo|mial|admis)$", local_part):
        return False
    if (
        re.match(r"^\d{3,}[-._]?(?:info|contact|office|admin|sales|support|service|emergency|quotes|hello)\b", local_part)
        or re.match(r"^\d{6,}[-._a-z]", local_part)
        or re.match(r".*\d{3}[-.\s]?\d{3}[-.\s]?\d{4}[a-z]", local_part)
    ):
        return False
    if "remdiation" in local_part or "plubming" in local_part:
        return False
    blocked_locals = ['po', 'ap', 'ar', 'test', 'yourname', 'name', 'email', 'sample', 'demo', 'johndoe', 'john.doe', 'janedoe', 'user', 'placeholder', 'filler']
    if not allow_career_roles:
        blocked_locals.append('hr')
    if local_part in blocked_locals:
        return False
    if el in PLACEHOLDER_EMAILS or any(ph in el for ph in ('user@domain', 'info@example', 'test@test', 'you@email', 'jane@email', 'email@website', 'mymail@mailservice')):
        return False
    email_domain = el.split("@")[-1].rstrip(".")
    if "." not in email_domain or email_domain in BLOCKED_EMAIL_DOMAINS:
        return False
    tld = email_domain.rsplit(".", 1)[-1]
    if not re.match(r"^[a-z]{2,12}$", tld):
        return False
    if not allow_global_tlds and eff_restoration and any(email_domain.endswith(tld_bad) for tld_bad in NON_US_TLDS):
        return False
    if email_domain.endswith(('.gov', '.mil')):
        return False
    if not allow_global_tlds and eff_restoration and email_domain.endswith(('.org', '.edu')):
        return False
    if eff_restoration and not allow_global_tlds and any(b in email_domain for b in (
        '211info', 'conservice', 'calidadent', 'dental', 'dentistry', 'orthodont', 'chiropract', 'veterinar', 'realtor', 'lawfirm',
        'secureserver.net', 'weebly.com', 'jobber.com', 'housecallpro.com', 'servicetitan.com', 'typeform.com', 'jotform.com',
        'hubspot.com', 'mailchimp.com', 'constantcontact.com', 'calendly.com',
    )):
        return False
    domain_block_list = BLOCKED_DOMAINS if eff_restoration else DIRECTORY_AND_SOCIAL_DOMAINS
    if any(b in email_domain for b in domain_block_list):
        return False
    if any(bad in email_domain for bad in (
        'domain.com', 'example.com', 'email.com', 'test.com', 'website.com', 'mailservice.com',
        'gmial.com', 'gmal.com', 'gmai.com', 'gmaill.com', 'yaho.com', 'yhoo.com', 'hotmal.com', 'outlok.com', 'outllok.com',
    )):
        return False
    if any(email_domain.endswith(bad_tld) for bad_tld in ('.con', '.vom', '.cm', '.ocm')):
        return False
    if eff_restoration and (not allow_career_roles) and any(b in email_domain for b in ('servpro', 'puroclean', 'pauldavis', 'servicemaster', 'advantaclean', 'mrrooter', 'rooter2', 'zplumberz', 'restoration1', 'restorationone', 'firstonsite', 'blusky', 'rytech')):
        return False
    junk_prefixes = [
        'sentry', 'wixpress', 'support@', 'tickets@', 'ticket@', 'zendesk@', 'freshdesk@', 'helpscout@',
        'alert@', 'alerts@', 'schedule@', 'dot@', 'host@', 'deepwaterhost@',
        'privacy@', 'abuse@', 'noreply', 'no-reply',
        'mailer-daemon', 'donotreply', 'webmaster@', 'hostmaster@', 'admin@', 'helpdesk@',
        'billing@', 'postmaster@',
        'newsroom@', 'editorial@', 'webadmin@',
        'purchaseorder@', 'accounting@', 'invoices@',
        'payroll@', 'legal@', 'dmca@', 'compliance@', 'security@',
        'welcome@', 'help@', 'subscriptions@', 'customersupport@',
        'confirmation@', 'appointments@', 'scheduling@', 'notifications@',
        'newsletter@', 'orders@', 'warranty@', 'do-not-reply@',
        'adminstration@', 'suport@', 'contac@', 'managment@', 'recption@', 'servcie@',
    ]
    if eff_restoration:
        junk_prefixes.extend([
            'marketing@', 'press@', 'pressrelease@', 'news@', 'editor@', 'tips@', 'pr@',
            'media@', 'feedback@', 'sales@',
            'webmaster', 'webdesign', 'vawagency', 'agency@', 'seo@', 'developer@', 'webdev@',
        ])
    if not allow_career_roles:
        junk_prefixes.extend(['careers@', 'jobs@', 'hr@'])
    if any(j in el for j in junk_prefixes):
        return False
    if eff_restoration and (not allow_career_roles) and el.startswith((
        'booking@', 'pressrelease@', 'press@', 'pr@', 'inquiries@', 'inquiry@',
        'custservice@', 'customerservice@', 'customercare@', 'reception@', 'workorders@', 'frontdesk@',
    )):
        return False
    if email_domain in FREE_EMAIL_DOMAINS:
        if local_part in ('info', 'contact', 'support', 'admin', 'sales', 'office', 'test', 'mail', 'hello', 'user', 'name', 'email', 'inquiry', 'impallari'):
            return False
        if eff_restoration and any(ag_tok in local_part for ag_tok in ('agency', 'webdesign', 'webdev', 'seoagency', 'marketingpro')):
            return False
        if len(local_part) >= 28:
            return False
    dom_slug = email_domain.split(".", 1)[0]
    site_root_slug = _root_domain(website_domain).split(".", 1)[0] if website_domain else ""
    if eff_restoration and (not allow_global_tlds) and (is_doorway_slug_str(dom_slug) or is_doorway_slug_str(site_root_slug) or (email_domain in FREE_EMAIL_DOMAINS and is_doorway_slug_str(local_part))):
        if email_domain not in FREE_EMAIL_DOMAINS:
            return False
        if local_part in ("info", "hello", "contact", "quote", "quotes", "estimates", "team", "admin", "office", "service", "sales", "help") or is_doorway_slug_str(site_root_slug) or is_doorway_slug_str(local_part):
            return False
    if website_domain and email_domain not in FREE_EMAIL_DOMAINS:
        site_root = _root_domain(website_domain)
        mail_root = _root_domain(email_domain)
        if site_root and mail_root and site_root != mail_root:
            site_slug = site_root.split(".")[0]
            mail_slug = mail_root.split(".")[0]
            if len(mail_slug) < 7 or len(site_slug) < 7 or (site_slug[:7] not in mail_slug and mail_slug[:7] not in site_slug):
                return False
    return True

GENERIC_BRAND_TOKENS = (
    "water damage", "24/7", "24 hour", "emergency ", "flood damage",
    "water, fire", "contact", "home", "about", "service", "storm damage",
    "flood &", "flood and", "mitigation &", "waterproofing consultant",
    "residential plumbing", "plumber in ", "drains &", "iicrc",
    "global locator", "locator", "free ", "concrete contractor",
)


def _is_generic_brand(name: str) -> bool:
    """Returns True if a scraped or LLM-suggested company title is a generic SEO/directory/page heading or phone string."""
    clean = re.sub(r"^[›»•|\-–—\s]+", "", (name or "").strip())
    low = clean.lower()
    if not low or len(low) < 4:
        return True
    if any(sym in (name or "") for sym in ("›", "»")):
        return True
    if low in ("water", "plumbing", "restoration", "mold", "flood"):
        return True
    if re.match(r"^\d+\s+", low) or sum(1 for c in low if c.isdigit()) >= 4 or re.search(r"\(\d{3}\)|\d{3}[-.\s]\d{3}", low):
        return True
    if low in ("about us", "home", "contact", "contact us", "services", "iicrc", "same", "storm damage", "orlando office", "my blog", "blog", "news", "article", "articles", "guide", "guides", "wiki", "just another wordpress site", "home page", "welcome", "support hub", "help center", "help desk", "customer support", "customer portal", "service center", "press release", "newsroom", "zipappointments", "firstpost"):
        return True
    if re.match(r"^[a-z .'-]+,\s*[a-z]{2}(?:\s+.*)?$", low) and any(
        svc in low for svc in ("plumber", "plumbing", "contractor", "restoration", "mitigation", "water damage", "water outage", "mold removal", "reconstruction")
    ):
        return True
    if re.match(r"^[a-z .'-]+,\s*[a-z]{2}$", low) and not re.search(r",\s*(?:pc|pa|lp)\s*$", low):
        return True
    if " " not in low and len(low) >= 14 and any(k in low for k in ("water", "flood", "mold", "restoration", "damage", "cleanup", "frenchdrain")):
        return True
    if re.search(r"\b(?:restoration|plumbing|plumber|water damage|water mitigation|waterproofing|mold remediation|mold removal|mold inspection|sewage backup|drainage and waterproofing|concrete contractor|reconstruction contractor)\b", low) and (
        " in " in low or " & " in low or " and " in low or " of " in low or re.search(r"\s+[a-z]{2}$", low) or "fort myers" in low or "south bend" in low or "grand prairie" in low
    ):
        return True
    if "water outage" in low or "outage today" in low or "outage report" in low or "services that" in low or "that save" in low:
        return True
    if low in ("request an", "get a", "learn more", "schedule now", "on site in under 1 hr"):
        return True
    return low.startswith(GENERIC_BRAND_TOKENS) or any(
        tok in low for tok in ("iicrc", "global locator", "about us", "free local quote", "211info", "conservice", "wikipedia", "reddit", "quora", "restoreradar", " companies", "request an", "my blog", "wordpress", "under 1 hr", "under an hour", "free estimate", "on site in", "concrete contractor", "better business bureau", "website program", "support hub", "help center", "customer support", "booking software", "appointment setting", "zipappointments", "firstpost", "panasonic")
    )


WATER_TRADE_KEYWORDS = (
    "water damage", "restoration", "mitigation", "remediation", "flood",
    "mold", "plumb", "waterproof", "basement", "crawl space", "sewage",
    "fire damage", "dry out", "dry-out", "extraction", "structural drying",
)


def _is_relevant_trade_site(site_text: str, domain: str = "", title: str = "") -> bool:
    """Deterministic fast check verifying scraped text actually belongs to restoration/water/plumbing trades."""
    blob = f"{title} {domain} {site_text}".lower()
    if len((site_text or "").strip()) < 100 and not domain:
        return False
    aggregator_signals = (
        "top 10 ", "best plumbers in", "find local contractors", "get free quotes from",
        "we connect homeowners", "compare local ", "verified reviews directory", "business directory",
        "support hub", "help center", "click the widget", "live customer support", "warranty registration",
        "zipappointments", "appointment setting", "b2b appointment", "saas platform", "software platform",
        "appointment software", "booking software", "scheduling software", "consumer electronics",
        "water outage", "outage report", "outage reports", "trackoutages",
        "claims management & billing", "restoration claims management", "xactimate billing",
        "press release", "newsroom",
    )
    if any(ag in blob for ag in aggregator_signals):
        return False
    non_trade = (
        "dentist", "dental", "orthodont", "veterinar", "chiropract", "attorney", "law firm",
        "realtor", "real estate", "church", "restaurant", "beauty salon", "auto repair", "calidadent",
        "marketing agency", "lead generation agency", "concrete contractor",
        "roofing", "roofer", "siding and gutters", "solar panel", "lawn care", "tree service", "pest control",
        "panasonic", "television", "camera lens", "digital news",
        "carpet cleaning", "carpet & upholstery", "upholstery cleaning", "rug cleaning", "clean rug", "floor medics",
        "surplus cleaning", "janitorial", "commercial cleaning", "office cleaning", "house cleaning", "maid service",
        "furniture restoration", "antique restoration", "wood refinishing", "cabinet refinishing",
        "water softener", "water filtration", "reverse osmosis", "water purifier", "in-home water test",
        "backflow testing", "backflow prevention", "pool cleaning", "pool service", "portable toilet", "grease trap",
        "waste water treatment", "wastewater treatment", "sanitary sewer treatment", "public works",
        "emergency tarps", "crime scene cleanup", "hoarding cleanup", "environmental",
        "counseling", "counselor", "psychotherap", "therapist", "massage therapy", "physical therapy",
        "muscle restoration", "mental health", "addiction recovery", "ministry",
    )
    td_low = f"{title} {domain}".lower()
    if any(t in td_low for t in ("counseling", "counselor", "psychotherap", "therapist", "massage", "muscle restoration", "physical therapy", "mental health")):
        return False
    if any(bad_td in td_low for bad_td in ("carpet", "rug", "furniture", "surplus", "softener", "filtration", "backflow", "cleanwater", "dpure", "janitorial", "tarps", "floormedics", "bioone", "davenport", "wastewater")) and "water damage" not in blob:
        return False
    if any(nt in blob for nt in non_trade):
        core_hits = sum(1 for kw in ("water damage", "water mitigation", "mold remediation", "flood cleanup", "water extraction", "sewage cleanup", "burst pipe") if kw in blob)
        if core_hits < 2 or any(bad_td in td_low for bad_td in ("roof", "carpet", "rug", "furniture", "softener", "filtration", "surplus", "backflow", "academy", "tarps", "floormedics", "davenport")):
            return False
    return any(kw in blob for kw in WATER_TRADE_KEYWORDS)


_SLUG_KNOWN_WORDS = {
    "restoration", "remediation", "mitigation", "waterproofing", "remarkable", "charlestons",
    "construction", "contracting", "contractors", "engineering", "environment", "environmental",
    "plumbing", "heating", "cooling", "conditioning", "mechanical", "electric", "electrical",
    "cleaners", "cleaning", "cleanup", "emergency", "basement", "crawlspace", "drainage",
    "absolute", "prestige", "assure", "express", "specialties", "specialty", "builders",
    "building", "build", "busters", "plumber", "plumbers", "restore", "restores", "recovery",
    "solutions", "solution", "property", "services", "service", "septic", "septics", "sewer",
    "drains", "drain", "rooter", "boilers", "boiler", "damage", "water", "flood", "mold",
    "fire", "smoke", "storm", "rapid", "first", "direct", "elite", "premier", "priority",
    "quality", "precision", "national", "american", "complete", "total", "classic", "modern",
    "company", "group", "team", "pros", "crew", "care", "relief", "brents", "walter",
    "calderon", "highrock", "chicago", "seattle", "boston", "denver", "dallas", "atlanta",
    "phoenix", "austin", "miami", "tampa", "serve", "north", "south", "east", "west",
    "core", "value", "prime", "tech", "essential", "night", "day", "all", "one", "in",
    "usa", "hvac", "phc", "llc", "inc", "and", "the", "for", "of", "call", "pro", "a1",
    "247", "365", "dry", "air", "eco", "home", "homes", "house", "roof", "leak", "pipe",
    "flow", "well", "pump",
}
_SLUG_STATE_TOKENS = {
    "va", "fl", "tx", "ct", "nc", "sc", "pa", "nj", "ga", "oh", "ny",
    "az", "co", "md", "ca", "ok", "ar", "la", "wy", "ms", "wa", "me", "nw",
}
_SLUG_SHORT_BOUNDARY_ONLY = _SLUG_STATE_TOKENS | {"inc", "llc", "co", "and", "for", "of", "the", "in", "pro", "a1", "all", "one", "day", "way", "air", "dry", "eco", "top", "new", "usa"}


def _segment_concatenated_slug(text: str) -> str:
    """Segments unspaced lowercase trade names/domains cleanly via boundary-safe DP word segmentation."""
    raw = (text or "").strip()
    if not raw or " " in raw or len(raw) < 9:
        return raw
    # Preserve mixed camelCase like NMDwellSmith (at least 2 uppercase letters AND lowercase)
    upper_cnt = sum(1 for c in raw if c.isupper())
    lower_cnt = sum(1 for c in raw if c.islower())
    if upper_cnt >= 2 and lower_cnt >= 2:
        spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", raw)
        return spaced

    s = re.sub(r"[^a-z0-9]", "", raw.lower())
    if not s:
        return raw

    n = len(s)
    # DP over (i, prev_was_known): find minimum penalty segmentation without splitting short tokens out of unknown words
    all_vocab = _SLUG_KNOWN_WORDS | _SLUG_STATE_TOKENS
    neg_inf = -10**9
    memo: Dict[tuple, tuple] = {}

    def _solve(pos: int, prev_known: bool):
        if pos == n:
            return (0, [])
        key = (pos, prev_known)
        if key in memo:
            return memo[key]
        best = (neg_inf, [])

        # Option 1: match a dictionary token starting at pos
        for end in range(pos + 2, n + 1):
            w = s[pos:end]
            if w not in all_vocab:
                continue
            if w in _SLUG_SHORT_BOUNDARY_ONLY or len(w) <= 3:
                # Short (<=3 char) tokens must NEVER carve off part of an unknown word/surname ('all'+'ens')
                if pos > 0 and not prev_known and w not in ("llc", "inc"):
                    continue
                if end < n:
                    min_after = 4 if (w in _SLUG_STATE_TOKENS and pos == 0) else 2
                    has_next_known = any(
                        s[end:e2] in all_vocab
                        and len(s[end:e2]) >= min_after
                        and (len(s[end:e2]) >= 4 or s[end:e2] in ("in", "co", "llc", "inc", "and", "one"))
                        for e2 in range(end + min_after, n + 1)
                    )
                    if not has_next_known:
                        continue
                if w == "and":
                    has_next_known = any(s[end:e2] in _SLUG_KNOWN_WORDS and len(s[end:e2]) >= 3 for e2 in range(end + 3, n + 1))
                    if pos == 0 or (not prev_known) or (not has_next_known):
                        continue
                if w == "in":
                    has_next_known = any(s[end:e2] in _SLUG_KNOWN_WORDS and len(s[end:e2]) >= 3 for e2 in range(end + 3, n + 1))
                    if pos == 0 or (not prev_known) or (not has_next_known):
                        continue
            sub_score, sub_toks = _solve(end, True)
            if sub_score <= neg_inf // 2:
                continue
            w_score = (len(w) * len(w)) if w not in _SLUG_STATE_TOKENS else 5
            if w in ("inc", "llc", "co") and end < n and not any(s[end:e2] in _SLUG_KNOWN_WORDS for e2 in range(end + 3, n + 1)):
                w_score -= 10
            cand = (w_score + sub_score, [w] + sub_toks)
            if cand[0] > best[0]:
                best = cand

        # Option 2: emit an unknown chunk [pos:end] ONLY when followed by a known boundary (or end of string)
        for end in range(pos + 2, n + 1):
            chunk = s[pos:end]
            if chunk in all_vocab:
                continue
            if len(chunk) == 2 and pos != 0:
                continue
            min_next_len = 7 if len(chunk) == 2 else 4
            if end < n:
                has_next = any(
                    (s[end:e2] in _SLUG_KNOWN_WORDS and len(s[end:e2]) >= min_next_len)
                    for e2 in range(end + min_next_len, n + 1)
                )
                if not has_next:
                    continue
            sub_score, sub_toks = _solve(end, False)
            if sub_score <= neg_inf // 2:
                continue
            unk_pen = -(len(chunk) + (14 if len(chunk) == 2 else 6))
            cand = (unk_pen + sub_score, [chunk] + sub_toks)
            if cand[0] > best[0]:
                best = cand

        memo[key] = best
        return best

    _best_score, tokens = _solve(0, True)
    if not tokens:
        return raw.title()

    # Trim trailing corporate tokens ('llc', 'inc', and redundant trailing 'co' when 2+ words already exist)
    while len(tokens) > 1 and (tokens[-1] in ("llc", "inc") or (tokens[-1] == "co" and len(tokens) >= 3)):
        tokens.pop()
    if len(tokens) <= 1:
        return raw.title()

    acronyms = {"usa", "hvac", "phc", "a1"} | {st for st in _SLUG_STATE_TOKENS if len(st) == 2 and st != "co"}
    out_t = []
    for idx_t, t in enumerate(tokens):
        if t == "and" and out_t and idx_t < len(tokens) - 1:
            out_t.append("&")
        elif t == "247":
            out_t.append("24/7")
        elif t in acronyms or (len(t) == 2 and idx_t == 0 and t not in ("co", "all", "day", "dry", "air", "eco")):
            out_t.append(t.upper())
        else:
            out_t.append(t.capitalize())
    return " ".join(out_t)


def _normalize_trade_company_name(name: str) -> str:
    """Decodes HTML entities, strips corporate suffixes/trailing punctuation, fixes ALL CAPS & concatenated slugs."""
    import html as _html
    clean = _html.unescape(name or "").strip(" \t\r\n|-,/")
    clean = re.sub(r"^[›»•|\-–—\s]+", "", clean)
    clean = re.sub(r"\s*/\s*(?:ESP|Main|ENG|EN)\b", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\((?:Main|24/7)\)\s*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r",?\s*\b(?:LLC|L\.L\.C\.|Inc\.?|Corp\.?|Co\.?|Ltd\.?)\s*\.?$", "", clean, flags=re.IGNORECASE).strip(" ,.-/")
    clean = re.sub(r"\s+\b(?:Com|Net|Org)\b\s*$", "", clean, flags=re.IGNORECASE).strip(" ,.-/")
    clean = re.sub(r"\bAndgeneralcontracting\b", "& General Contracting", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndgas\b", "& Gas", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndheating\b", "& Heating", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndcooling\b", "& Cooling", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndmechanical\b", "& Mechanical", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAnddrain\b", "& Drain", clean, flags=re.IGNORECASE)
    # Strip trailing lowercase comma-separated service lists appended after a brand name (e.g. 'DRYPLUS RESTORATION water, mold')
    clean = re.sub(r"\s+(?:water|mold|fire|sewer|plumbing|drain|heating|cooling)(?:\s*,\s*[a-zA-Z]+)+$", "", clean, flags=re.IGNORECASE).strip(" ,.-/")
    if not clean:
        return ""
    if " " not in clean and len(clean) >= 11:
        seg = _segment_concatenated_slug(clean)
        if seg:
            clean = seg
    # Fix ALL CAPS strings or ALL CAPS multi-letter words (keeping genuine short acronyms)
    acronyms = {"AAA", "USA", "HVAC", "PHC", "TMG", "NKE", "ACT", "NW", "SI", "SW", "TX", "FL", "GA", "NC", "VA", "CT", "PA", "MS", "ME", "WA", "MD", "CAT", "WMC", "CNR"}
    words = []
    for idx_w, w in enumerate(clean.split()):
        letters_w = [c for c in w if c.isalpha()]
        wu = w.upper().strip(".,")
        if len(letters_w) >= 4 and all(c.isupper() for c in letters_w):
            if wu in acronyms:
                words.append(w.upper())
            elif wu == "AND" and idx_w > 0:
                words.append("&")
            else:
                words.append(w.capitalize())
        elif len(letters_w) >= 2 and all(c.isupper() for c in letters_w) and wu == "AND" and idx_w > 0:
            words.append("&")
        else:
            words.append(w)
    clean = " ".join(words)
    clean = re.sub(r"\s{2,}", " ", clean).strip(" ,.-/")
    return clean


def _strip_domain_brand(text: str) -> str:
    """Normalizes bare URL/domain strings (e.g. www.NMDwellSmith.com) into spaced Title Case brand names."""
    raw_val = (text or "").strip(" |-/.,")
    if not raw_val:
        return ""
    if " " not in raw_val and re.match(r"^(?:https?://|www\.)|[a-z0-9-]+\.(?:com|net|org|io|co|biz|us|info)(?:/.*)?$", raw_val, re.IGNORECASE):
        stem = re.sub(r"^(?:https?://)?(?:www\.)?", "", raw_val, flags=re.IGNORECASE)
        stem = re.sub(r"\.(?:com|net|org|io|co|biz|us|info)(?:/.*)?$", "", stem, flags=re.IGNORECASE)
        stem = stem.replace("-", " ").replace("_", " ").strip()
        if stem:
            if " " not in stem and (stem.islower() or (len(stem) >= 13 and sum(1 for c in stem if c.isupper()) <= 2)):
                return _segment_concatenated_slug(stem)
            spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", stem)
            words = spaced.split()
            out_words = []
            for w in words:
                out_words.append(w if (w.isupper() and len(w) <= 4) else (w[0].upper() + w[1:] if len(w) > 1 else w.upper()))
            return " ".join(out_words)
    return _normalize_trade_company_name(raw_val)


def _clean_brand(raw_title: str, dom_slug: str) -> str:
    """Extracts a clean local brand name from page title or domain slug without doorway/directory headings."""
    import html as _html
    raw_clean = _html.unescape(raw_title or "")
    parts = [p.strip() for p in re.split(r'\s*(?:\||—|–|-|:|›|»|•)\s*', raw_clean) if p.strip()]
    chosen = ""
    for p in parts:
        cleaned_p = _strip_domain_brand(p)
        if 4 <= len(cleaned_p) <= 45 and not _is_generic_brand(cleaned_p):
            chosen = cleaned_p
            break
    if not chosen and parts:
        chosen = _strip_domain_brand(parts[0])
    chosen = _strip_domain_brand(chosen)
    if len(chosen) > 40:
        chosen = chosen[:38].rsplit(' ', 1)[0]
    trailing_stop = {"in", "and", "for", "of", "the", "to", "with", "at", "by", "&", "-", "llc", "inc", "pro"}
    words = chosen.split()
    while len(words) > 1 and words[-1].lower().strip(",.") in trailing_stop:
        words.pop()
    result = _strip_domain_brand(" ".join(words).strip(" ,.-"))
    if (_is_generic_brand(result) or (len(result) < 6 and dom_slug and len(dom_slug) > len(result) + 2)) and dom_slug and len(dom_slug) >= 4:
        if "-" in dom_slug:
            result = _normalize_trade_company_name(dom_slug.replace("-", " ").title())
        else:
            result = _segment_concatenated_slug(dom_slug)
    return "" if _is_generic_brand(result) else result


def _extract_json_ld_details(html: str) -> Dict[str, str]:
    """Extracts authoritative business brand & founder name cleanly from Schema.org JSON-LD blocks (0ms, $0)."""
    import json as _json
    out = {"company_name": "", "founder": ""}
    if not html or "application/ld+json" not in html.lower():
        return out
    from core.clean_copywriter import _safe_first_name
    for block in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.I | re.S):
        try:
            data = _json.loads(block.strip())
        except Exception:
            continue
        items = data if isinstance(data, list) else (data.get("@graph", [data]) if isinstance(data, dict) else [])
        for obj in items:
            if not isinstance(obj, dict):
                continue
            otype = str(obj.get("@type") or "").lower()
            if any(k in otype for k in ("business", "organization", "plumber", "contractor", "homeandconstruction")):
                nm = str(obj.get("name") or obj.get("legalName") or "").strip()
                if nm and 3 <= len(nm) <= 42 and not _is_generic_brand(nm) and not out["company_name"]:
                    out["company_name"] = nm
                for key in ("founder", "employee"):
                    fobj = obj.get(key)
                    if isinstance(fobj, list) and fobj:
                        fobj = fobj[0]
                    furl = str(fobj.get("@id") or fobj.get("url") or "").lower() if isinstance(fobj, dict) else ""
                    if "/author/" in furl:
                        continue
                    fnm = str(fobj.get("name") if isinstance(fobj, dict) else fobj or "").strip()
                    if fnm and not fnm.islower() and _safe_first_name(fnm) and not out["founder"]:
                        out["founder"] = fnm
            elif "person" in otype and not out["founder"]:
                purl = str(obj.get("@id") or obj.get("url") or "").lower()
                if "/author/" in purl or obj.get("worksFor") and "/author/" in str(obj.get("image") or "").lower():
                    continue
                fnm = str(obj.get("name") or "").strip()
                if fnm and not fnm.islower() and " " in fnm and _safe_first_name(fnm):
                    out["founder"] = fnm
    return out


def _inspect_site_conversion_signals(raw_html: str = "", plain_text: str = "", url: str = "") -> Dict[str, Any]:
    """Detects live chat/SMS widgets, paid ad pixels, self-booking funnels, enterprise markers, and outdated-site signals."""
    raw_low = (raw_html or "").lower()
    txt_low = (plain_text or "").lower()
    both = f"{raw_low} {txt_low}"
    has_chat_or_sms = any(
        tok in both
        for tok in (
            "intercom", "drift.com", "js.driftt.com", "podium.com", "birdeye",
            "tidio", "tawk.to", "livechat", "crisp.chat", "zendesk", "freshchat",
            "text us", "sms us", "send us a text", "chat with us", "live chat",
        )
    )
    has_ad_pixels = any(
        tok in raw_low
        for tok in (
            "googletagmanager", "gtag(", "googleadservices", "gclid",
            "fbevents", "fbq(", "snap.licdn.com", "linkedin_insight",
            "tiktok.com/i18n/pixel",
        )
    )
    has_booking_widget = any(
        tok in both
        for tok in (
            "calendly.com", "cal.com/", "acuityscheduling", "oncehub",
            "youcanbook.me", "meetings.hubspot.com", "housecallpro.com/book",
            "servicetitan", "schedule online", "book online",
            "book an appointment", "schedule a demo", "self-booking",
        )
    )
    is_enterprise_giant = len((plain_text or "").strip()) >= 120 and any(
        tok in txt_low
        for tok in (
            "fortune 500", "investor relations", "nyse:", "nasdaq:", "s&p 500",
            "global headquarters", "worldwide locations", "subsidiary of",
            "10,000+ employees", "1000+ employees", "publicly traded",
        )
    )
    claims_247 = any(k in txt_low for k in ("24/7", "24 hour", "24-hour", "after hours", "after-hours emergency"))
    has_contact_form = ("<form" in raw_low) or any(
        k in txt_low for k in ("contact us", "request a quote", "free estimate", "consultation", "get a quote", "fill out the form")
    )
    has_viewport = bool(re.search(r'<meta[^>]+name=["\']viewport["\']', raw_low))
    missing_mobile_viewport = bool(raw_low) and ("<html" in raw_low or "<head" in raw_low or "<body" in raw_low) and (not has_viewport)
    no_https = bool((url or "").strip().lower().startswith("http://"))
    stale_years = [int(y) for y in re.findall(r"(?:©|copyright|\(c\))\s*(?:19\d\d\s*[-–]\s*)?(20[012]\d|199\d)\b", txt_low)]
    stale_copyright_year = max(stale_years) if stale_years else 0
    if not (1995 <= stale_copyright_year <= 2022):
        stale_copyright_year = 0
    legacy_html_markup = bool(raw_low) and (
        any(tok in raw_low for tok in ("<marquee", "<font ", "jquery-1.", "jquery/1."))
        or (raw_low.count("<table") >= 3 and not has_viewport)
    )
    needs_site_redesign = any((missing_mobile_viewport, no_https, bool(stale_copyright_year), legacy_html_markup))
    return {
        "has_chat_or_sms_widget": has_chat_or_sms,
        "has_ad_pixels": has_ad_pixels,
        "has_booking_widget": has_booking_widget,
        "is_enterprise_giant": is_enterprise_giant,
        "claims_247": claims_247,
        "has_contact_form": has_contact_form,
        "missing_mobile_viewport": missing_mobile_viewport,
        "no_https": no_https,
        "stale_copyright_year": stale_copyright_year,
        "legacy_html_markup": legacy_html_markup,
        "needs_site_redesign": needs_site_redesign,
    }


def _extract_rich_company_intel(
    raw_html: str = "",
    plain_text: str = "",
    url: str = "",
    company_name: str = "",
    decision_maker: str = "",
    is_restoration: bool = True,
) -> Dict[str, Any]:
    """
    Deep deterministic website reader (0ms, $0 LLM cost):
    Extracts verifiable facts strictly from the prospect's real site HTML & text
    so outbound emails reference specific details unique to THAT business.
    """
    raw = raw_html or ""
    txt = plain_text or ""
    low = txt.lower()
    raw_low = raw.lower()
    sig = _inspect_site_conversion_signals(raw_html=raw, plain_text=txt, url=url)

    # Prioritize headings/title when identifying primary services so tiny footer links don't mislabel a plumber
    heading_chunks = re.findall(r"<(?:title|h1|h2)[^>]*>(.*?)</(?:title|h1|h2)>", raw, re.IGNORECASE | re.DOTALL)
    heading_blob = " ".join(re.sub(r"<[^>]+>", " ", h) for h in heading_chunks).lower()

    services: List[str] = []
    if is_restoration:
        service_catalog = (
            ("well pump repair", ("well pump", "well service", "well drilling")),
            ("repiping", ("repipe", "repiping")),
            ("tankless water heaters", ("tankless", "water heater")),
            ("slab leak detection", ("slab leak", "leak detection")),
            ("sewer & drain clearing", ("sewer", "drain cleaning", "hydro jet", "hydro-jet", "rooter")),
            ("crawl space encapsulation", ("crawl space", "crawlspace")),
            ("basement waterproofing", ("basement waterproofing", "sump pump")),
            ("mold remediation", ("mold remediation", "mold removal", "black mold")),
            ("fire & smoke restoration", ("fire damage", "fire and water", "smoke damage")),
            ("sewage cleanup", ("sewage cleanup", "sewage backup")),
            ("water damage mitigation", ("water damage", "water mitigation", "flood cleanup", "water extraction", "structural drying")),
        )
        for label, keys in service_catalog:
            in_heading = any(k in heading_blob for k in keys)
            body_hits = sum(low.count(k) for k in keys)
            if in_heading or (body_hits >= 2 and label != "mold remediation") or body_hits >= 3:
                if label not in services:
                    services.append(label)
            if len(services) >= 3:
                break
    else:
        for label, keys in (
            ("custom home construction", ("custom home", "remodel")),
            ("commercial HVAC", ("commercial hvac", "rooftop unit")),
            ("cosmetic & implant dentistry", ("cosmetic dentistry", "dental implants", "invisalign", "orthodontics", "veneers")),
            ("family dental care", ("dental", "dentist", "dentistry", "teeth cleaning")),
            ("medical & medspa treatments", ("medspa", "botox", "laser", "aesthetic", "clinic", "patient")),
            ("legal representation", ("law firm", "attorney", "litigation", "personal injury")),
            ("enterprise demos", ("book a demo", "schedule a demo", "platform")),
        ):
            if any(k in heading_blob or low.count(k) >= 2 for k in keys):
                services.append(label)
            if len(services) >= 3:
                break
        if not services:
            h_clean = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)).strip() for h in heading_chunks]
            for hc in h_clean:
                if 6 <= len(hc) <= 55 and not _is_generic_brand(hc) and (company_name or "").lower() not in hc.lower():
                    services.append(hc.lower())
                    break

    ownership_note = ""
    if any(k in low for k in ("family-owned", "family owned", "family run", "family business")):
        ownership_note = "family-owned"
    elif any(k in low for k in ("veteran-owned", "veteran owned")):
        ownership_note = "veteran-owned"
    elif any(k in low for k in ("locally owned", "locally operated", "owner-operated", "owner operated")):
        ownership_note = "locally owned"

    years_or_founded = ""
    m_since = re.search(r"\b(?:since|founded\s+in|established\s+in|est\.?)\s+(19\d\d|20[01]\d)\b", low)
    if m_since:
        years_or_founded = f"operating since {m_since.group(1)}"
    else:
        m_yrs = re.search(r"\b(?:over\s+)?(\d{2}\+?)\s+years\s+(?:of\s+)?experience\b", low)
        if m_yrs:
            years_or_founded = f"{m_yrs.group(1)} years in business"

    office_hours = ""
    m_hrs = re.search(
        r"\b(?:mon(?:day)?\s*[-–to]+\s*fri(?:day)?(?:\s*[:\-]?\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s*[-–to]+\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?)\b",
        low,
    )
    if m_hrs and not sig["claims_247"]:
        office_hours = re.sub(r"\s+", " ", m_hrs.group(0)).strip()

    has_live_answering_service = any(
        tok in low
        for tok in (
            "actual person answers",
            "live person answers",
            "real person answers 24/7",
            "answered by a live person",
            "answered live 24/7/365",
            "live receptionists answer",
            "ruby receptionists",
            "smith.ai",
            "answerforce",
        )
    )

    if office_hours:
        intake_gap = "daytime_hours_voicemail"
    elif sig["has_contact_form"] and not sig["has_chat_or_sms_widget"] and not sig["has_booking_widget"]:
        intake_gap = "form_only_intake"
    elif sig["claims_247"] and not sig["has_chat_or_sms_widget"]:
        intake_gap = "emergency_no_text_backup"
    elif sig["has_chat_or_sms_widget"]:
        intake_gap = "has_chat_widget"
    else:
        intake_gap = "phone_only"

    website_age_signals: List[str] = []
    if sig["missing_mobile_viewport"]:
        website_age_signals.append("site lacks a mobile viewport meta tag")
    if sig["stale_copyright_year"]:
        website_age_signals.append(f"footer copyright still reads {sig['stale_copyright_year']}")
    if sig["no_https"]:
        website_age_signals.append("loads over unencrypted http")
    if sig["legacy_html_markup"]:
        website_age_signals.append("uses older table-based layout markup")

    facts: List[str] = []
    if ownership_note and years_or_founded:
        facts.append(f"{ownership_note} shop {years_or_founded}")
    elif ownership_note:
        facts.append(f"{ownership_note} team")
    elif years_or_founded:
        facts.append(years_or_founded)

    if services:
        facts.append(f"site focuses on {', '.join(services[:2])}")

    if is_restoration:
        if office_hours:
            facts.append(f"lists {office_hours} hours with callers outside hours waiting on voicemail")
        elif intake_gap == "form_only_intake":
            facts.append("contact page uses a standard web form without instant text/photo intake")
        elif sig["claims_247"] and not sig["has_chat_or_sms_widget"]:
            facts.append("24/7 emergency dispatch line without instant caller text/photo backup")
    else:
        if website_age_signals:
            facts.append(" and ".join(website_age_signals[:2]))
        if not sig["has_booking_widget"] and (sig["has_contact_form"] or "book" in low or "appointment" in low):
            facts.append("uses a static contact form with no online booking widget")

    return {
        "services": services,
        "ownership_note": ownership_note,
        "years_or_founded": years_or_founded,
        "office_hours": office_hours,
        "has_live_answering_service": has_live_answering_service,
        "has_chat_or_sms_widget": sig["has_chat_or_sms_widget"],
        "has_booking_widget": sig["has_booking_widget"],
        "has_ad_pixels": sig["has_ad_pixels"],
        "claims_247": sig["claims_247"],
        "needs_site_redesign": sig["needs_site_redesign"],
        "website_age_signals": website_age_signals,
        "intake_gap": intake_gap,
        "website_facts": facts[:4],
    }


def _extract_factual_site_signal(text: str, domain: str = "", raw_html: str = "", is_restoration: bool = True) -> str:
    """Builds a short factual 0ms observation strictly from scraped website text/HTML (never invents stats or dates)."""
    low = (text or "").lower()
    sig = _inspect_site_conversion_signals(raw_html=raw_html, plain_text=text, url=domain)
    intel = _extract_rich_company_intel(raw_html=raw_html, plain_text=text, url=domain, is_restoration=is_restoration)
    notes: List[str] = []
    if is_restoration:
        for sv in intel.get("services") or []:
            if sv not in notes:
                notes.append(sv)
            if len(notes) >= 2:
                break
        if intel.get("ownership_note"):
            notes.append(intel["ownership_note"])
        if intel.get("years_or_founded"):
            notes.append(intel["years_or_founded"])
        if sig["claims_247"] and not sig["has_chat_or_sms_widget"]:
            notes.append("24/7 emergency dispatch line")
        elif sig["claims_247"]:
            notes.append("24/7 emergency dispatch")
        elif intel.get("office_hours"):
            notes.append(f"office hours {intel['office_hours']}")
        elif not sig["has_chat_or_sms_widget"] and sig["has_contact_form"]:
            notes.append("form-only after-hours intake")
        return ", ".join(notes[:3]) if notes else ""
    if sig["has_ad_pixels"] and not sig["has_booking_widget"]:
        return "Active ad tracking with form-only intake / no self-booking link"
    if intel.get("website_age_signals"):
        age_txt = " & ".join(intel["website_age_signals"][:2])
        if intel.get("services"):
            return f"{intel['services'][0]}; {age_txt}"
        return age_txt
    if (sig["has_contact_form"] or "book" in low or "demo" in low or "consultation" in low) and not sig["has_chat_or_sms_widget"] and not sig["has_booking_widget"]:
        return "High-intent intake page without direct online booking"
    m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html or "", re.IGNORECASE | re.DOTALL)
    if m_title:
        clean_t = re.sub(r"\s+", " ", m_title.group(1)).strip()
        if 8 <= len(clean_t) <= 110 and not _is_generic_brand(clean_t):
            return clean_t[:95]
    return ""


def _decode_cfemail(hex_str: str) -> str:
    """Decodes Cloudflare data-cfemail hex XOR obfuscation to recover real contact emails."""
    try:
        raw = bytes.fromhex(hex_str.strip())
        if len(raw) < 4:
            return ""
        key = raw[0]
        decoded = "".join(chr(b ^ key) for b in raw[1:])
        return decoded if "@" in decoded and "." in decoded else ""
    except Exception:
        return ""


def verify_mx_detailed(email: str) -> Dict[str, Any]:
    """
    Verifies live DNS MX records and optional SMTP RCPT TO while separating genuine invalid domains
    (NXDOMAIN / NoAnswer / Null MX / SMTP 550 user unknown) from transient resolver/network timeouts.
    """
    if not email or "@" not in email:
        return {"valid": False, "state": "invalid", "reason": "invalid_email_format"}
    domain = email.split("@", 1)[1].strip().lower()
    if not domain or "." not in domain:
        return {"valid": False, "state": "invalid", "reason": "invalid_domain"}
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=4.0)
        if not answers:
            return {"valid": False, "state": "invalid", "reason": "empty_mx"}
        mx_hosts = [
            str(r.exchange).rstrip(".").strip().lower()
            for r in sorted(answers, key=lambda r: getattr(r, "preference", 10))
        ]
        valid_mx = [
            h
            for h in mx_hosts
            if h
            and h not in (".", "localhost", "127.0.0.1", "0.0.0.0")
            and not re.search(r"(?:^|\.)(?:park(?:ed|ing)?|sedoparking|bodis|expired|nullmx)(?:[.-]|$)|(?:^|\.)above\.com$", h)
        ]
        if not valid_mx:
            return {"valid": False, "state": "invalid", "reason": "null_or_parked_mx"}
        mx_hosts = valid_mx
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer) as exc:
        return {"valid": False, "state": "invalid", "reason": f"dns_{type(exc).__name__.lower()}"}
    except (dns.resolver.LifetimeTimeout, dns.resolver.NoNameservers, TimeoutError, OSError) as exc:
        return {"valid": False, "state": "transient", "reason": f"dns_transient_{type(exc).__name__.lower()}"}
    except Exception as exc:
        return {"valid": False, "state": "transient", "reason": f"dns_error_{type(exc).__name__.lower()}"}

    from core.nominative_enricher import is_port_25_blocked, mark_port_25_blocked, reset_port_25_streak
    primary_mx = mx_hosts[0] if mx_hosts else ""
    if primary_mx and not is_port_25_blocked():
        try:
            with smtplib.SMTP(primary_mx, 25, timeout=2.5) as smtp:
                reset_port_25_streak()
                smtp.helo("mail.outboundos.local")
                smtp.mail("verify@outboundos.local")
                code, msg = smtp.rcpt(email)
                msg_txt = msg.decode("utf-8", errors="ignore").lower() if isinstance(msg, bytes) else str(msg).lower()
                # Do NOT mark temp 4xx deferrals or full-mailbox 552 as non-existent user
                if code in (550, 551, 553, 511) or (
                    code not in (421, 450, 451, 452, 552)
                    and any(tok in msg_txt for tok in ("user unknown", "no such user", "does not exist", "recipient rejected", "mailbox unavailable"))
                ):
                    return {"valid": False, "state": "invalid", "reason": f"smtp_rcpt_{code}"}
        except (TimeoutError, OSError):
            mark_port_25_blocked()
        except Exception:
            pass
    return {"valid": True, "state": "valid", "reason": "ok", "mx_host": primary_mx}


DISPOSABLE_EMAIL_DOMAINS: Set[str] = {
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "yopmail.com", "tempmail.com",
    "temp-mail.org", "10minutemail.com", "sharklasers.com", "trashmail.com", "getnada.com",
    "maildrop.cc", "dispostable.com", "fakeinbox.com", "throwawaymail.com", "mintemail.com",
}

TRAP_LOCAL_PREFIXES: Set[str] = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "bounce", "bounces",
    "mailer-daemon", "postmaster", "hostmaster", "abuse", "spam", "unsubscribe",
}


def verify_email_before_send(
    email: str,
    stored_status: str = "",
    confidence: int = 0,
) -> Dict[str, Any]:
    """
    Mandatory pre-send checker ('Not valid, not sent'):
    1. Rejects dirty syntax, typos, trap locals, and disposable domains immediately.
    2. Blocks stored invalid / undeliverable / disposable / risky_catch_all verdicts without hitting SMTP.
    3. Verifies live DNS MX (rejecting Null MX / parked domains) + optional SMTP RCPT TO probe.
    4. Runs optional Hunter HTTPS API email-verifier when HUNTER_API_KEY is configured and verdict unknown.
    """
    clean = (email or "").strip().lower()
    if not clean or "@" not in clean:
        return {"valid": False, "state": "invalid", "reason": "invalid_format"}

    local_part, dom = clean.split("@", 1)
    if local_part in TRAP_LOCAL_PREFIXES:
        return {"valid": False, "state": "invalid", "reason": f"trap_local:{local_part}"}
    if dom in DISPOSABLE_EMAIL_DOMAINS:
        return {"valid": False, "state": "invalid", "reason": f"disposable_domain:{dom}"}

    if not is_clean_lead_email(clean, allow_career_roles=True, allow_global_tlds=True, is_restoration=False):
        return {"valid": False, "state": "invalid", "reason": "hygiene_rejected"}

    st_low = (stored_status or "").strip().lower()
    if st_low in ("invalid", "undeliverable", "disposable", "risky_catch_all", "risky_unverified", "bounced", "failed"):
        return {"valid": False, "state": "invalid", "reason": f"checker_rejected:{st_low}"}

    mx_res = verify_mx_detailed(clean)
    if mx_res.get("state") != "valid":
        return mx_res

    from config import settings
    hunter_key = (getattr(settings, "HUNTER_API_KEY", "") or "").strip()
    if hunter_key and st_low not in ("verified", "valid") and confidence < 85:
        try:
            with httpx.Client(timeout=3.5) as hc:
                hr = hc.get(
                    "https://api.hunter.io/v2/email-verifier",
                    params={"email": clean, "api_key": hunter_key},
                )
                if hr.status_code == 200:
                    data = (hr.json() or {}).get("data") or {}
                    verdict = str(data.get("status") or "").lower()
                    if verdict in ("invalid", "disposable") or bool(data.get("disposable")):
                        return {"valid": False, "state": "invalid", "reason": f"hunter_{verdict or 'disposable'}"}
        except Exception:
            pass

    return {"valid": True, "state": "valid", "reason": mx_res.get("reason") or "ok", "mx_host": mx_res.get("mx_host", "")}


def verify_mx(email: str) -> bool:
    """Verifies live DNS MX records (rejects RFC 7505 Null MX dot '.') and probes primary MX when reachable."""
    return bool(verify_mx_detailed(email).get("valid"))

async def _extract_site_intelligence_with_llm(
    site_text: str,
    url: str,
    candidate_emails: Optional[List[str]] = None,
    icp_description: str = "",
    campaign_mode: str = "missed_call_restoration",
) -> Dict[str, Any]:
    """Uses AI to score ICP fit, pick the highest-value decision-maker email, extract true brand & owner name, and find a factual pitch angle."""
    clean_txt = (site_text or "").strip()
    snippet = clean_txt if len(clean_txt) <= 1300 else f"{clean_txt[:700]} ... {clean_txt[-600:]}"
    if len(snippet) < 80:
        return {}
    try:
        from core.llm_client import llm, llm_priority
        cands = ", ".join((candidate_emails or [])[:10]) or "None"
        if campaign_mode == "job_search":
            fit_rule = (
                f"1. icp_fit_score (0-100): Target ICP is '{icp_description or 'Software/AI companies hiring developers or interns'}'. "
                "Score >=70 for real technology/product/engineering organizations; score <50 ONLY for spam directories, parked pages, or unrelated content farms."
            )
            email_rule = "2. best_email: pick the highest-value email from CANDIDATE EMAILS FOUND (founder/CTO/engineering lead/careers/jobs preferred, never invent emails)."
            sys_msg = "You evaluate target technology companies and select the best engineering/recruiting email from website text without guessing."
        elif campaign_mode != "missed_call_restoration":
            fit_rule = (
                f"1. icp_fit_score (0-100): Evaluate alignment with Target ICP '{icp_description or 'B2B companies'}'. "
                "Score <50 if this is an unrelated blog, listicle directory, or parked page; score >=70 if it matches the target company type."
            )
            email_rule = "2. best_email: pick the highest-value decision-maker email from CANDIDATE EMAILS FOUND (prefer personal/founder email over generic mailboxes, never invent emails)."
            sys_msg = "You qualify B2B organizations against the campaign ICP and pick the best decision-maker email from website text without guessing."
        else:
            fit_rule = "1. icp_fit_score (0-100): score <50 if this is a blog, directory, software article, franchise, or an SEO rank-and-rent doorway template with generic city+service titles and no real local team/brand identity."
            email_rule = "2. best_email: pick the highest-value email from CANDIDATE EMAILS FOUND (prefer real owner/personal email over info@, never invent emails)."
            sys_msg = "You qualify local businesses and pick the highest-value decision-maker email from real website text without guessing."

        prompt = (
            f"WEBSITE: {url}\nCANDIDATE EMAILS FOUND: {cands}\nPAGE TEXT:\n{snippet}\n\n"
            "Analyze this organization:\n"
            f"{fit_rule}\n"
            f"{email_rule}\n"
            "3. company_name: real short brand/company name (never a generic SEO title).\n"
            "4. owner_name & owner_title: explicit founder/owner/president/CEO/hiring lead name ONLY if written on this page (do NOT invent).\n"
            "5. pitch_angle: one concise 1-sentence factual observation strictly from PAGE TEXT (NEVER invent dates, customer counts, or unverified claims).\n"
            'Return ONLY JSON: {"icp_fit_score": 80, "best_email": "", "company_name": "", "owner_name": "", "owner_title": "", "pitch_angle": ""}'
        )
        with llm_priority("low"):
            res = await llm.generate_json(prompt, sys_msg)
        if isinstance(res, dict):
            best_em = str(res.get("best_email") or "").strip().lower()
            if best_em and candidate_emails and best_em not in candidate_emails:
                best_em = ""
            try:
                fit = max(0, min(100, int(res.get("icp_fit_score", 75))))
            except Exception:
                fit = 75
            return {
                "icp_fit_score": fit,
                "best_email": best_em,
                "company_name": str(res.get("company_name") or "").strip(),
                "owner_name": str(res.get("owner_name") or "").strip(),
                "owner_title": str(res.get("owner_title") or "").strip(),
                "pitch_angle": str(res.get("pitch_angle") or "").strip(),
            }
    except Exception:
        pass
    return {}


async def fetch_site_details(
    url: str,
    require_water_icp: bool = True,
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    icp_description: str = "",
    campaign_mode: str = "missed_call_restoration",
) -> Dict[str, Any]:
    """
    Crawls company site (homepage + focused contact/about/team subpages) to extract email, phone, and decision maker.
    Rejects non-trade sites deterministically when require_water_icp=True.
    """
    details: Dict[str, Any] = {'email': '', 'email_on_site': False, 'phone': '', 'decision_maker': '', 'pitch_angle': '', 'company_name': '', 'domain_pattern': '', 'social_profiles': {}, 'site_signals_meta': {}, 'company_intel': {}, 'site_text': '', 'active_90d': False, 'recency_delta': 0, 'reachable': False, 'rejected_icp': False}
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
    parsed = urlparse(url)
    root_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else url.rstrip('/')
    site_host = (parsed.netloc or "").lower().removeprefix("www.")
    collected_text_chunks: List[str] = []
    all_clean_candidates: List[str] = []

    def extract_from_html(html_src: str):
        import html as _html
        decoded = _html.unescape(html_src).replace("%40", "@")
        cf_emails = [_decode_cfemail(hx) for hx in re.findall(r'data-cfemail=["\']([0-9a-fA-F]{6,})["\']', decoded)]
        cf_emails = [e for e in cf_emails if e]
        mailto_emails = re.findall(r'mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,12})', decoded, re.I)
        visible_no_scripts = re.sub(r"<(?:script|style|head)\b[^>]*>.*?</(?:script|style|head)>|<!--.*?-->", " ", decoded, flags=re.IGNORECASE | re.DOTALL)
        plain_text = re.sub(r"<[^>]+>", " ", visible_no_scripts)
        plain_text = re.sub(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", "@", plain_text, flags=re.IGNORECASE)
        plain_text = re.sub(r"\s*(?:\[dot\]|\(dot\))\s*", ".", plain_text, flags=re.IGNORECASE)
        body_emails = EMAIL_REGEX.findall(plain_text)
        raw_emails = cf_emails + mailto_emails + [e for e in body_emails if e not in mailto_emails]

        clean_emails = []
        for e in raw_emails:
            el = e.lower().strip().rstrip('.,;:!?')
            if not is_clean_lead_email(
                el,
                website_domain=site_host,
                allow_career_roles=allow_career_roles,
                allow_global_tlds=allow_global_tlds,
                is_restoration=require_water_icp,
            ):
                continue
            if el not in clean_emails:
                clean_emails.append(el)
            if el not in all_clean_candidates:
                all_clean_candidates.append(el)

        chosen = ""
        role_prefixes = GENERIC_ROLE_PREFIXES + ("careers@", "jobs@", "hr@", "talent@", "hiring@")
        for e in clean_emails:
            if not e.startswith(role_prefixes) and is_personal_owner_email(e):
                chosen = e
                break
        if not chosen:
            for e in clean_emails:
                if not e.startswith(role_prefixes):
                    chosen = e
                    break
        if not chosen and clean_emails:
            chosen = clean_emails[0]

        phone = ""
        phones = PHONE_REGEX.findall(plain_text)
        if phones:
            phone = phones[0]

        dm = ""
        m = OWNER_TITLE_REGEX.search(plain_text)
        if m:
            cand_dm = next((g for g in m.groups() if g), "").strip()
            from core.clean_copywriter import _safe_first_name
            if _safe_first_name(cand_dm):
                dm = cand_dm

        from core.clean_copywriter import _safe_first_name
        jld = _extract_json_ld_details(html_src)
        if not dm and jld.get("founder") and _safe_first_name(jld["founder"]):
            dm = jld["founder"]
        if not dm and chosen:
            em_dm = infer_owner_from_email(chosen, company_name=jld.get("company_name") or details.get("company_name") or "", plain_text=plain_text)
            if em_dm:
                dm = em_dm
        if jld.get("company_name") and not details.get("company_name"):
            details["company_name"] = _normalize_trade_company_name(jld["company_name"])

        return chosen, phone, dm

    candidate_urls = [url]
    subpaths = ["/contact", "/contact-us", "/about-us", "/about", "/team", "/our-team", "/meet-the-team", "/leadership", "/company", "/our-story"]
    if allow_career_roles:
        subpaths.extend(["/careers", "/jobs"])
    for path in subpaths:
        u = f"{root_url}{path}"
        if u.rstrip('/') != url.rstrip('/') and u not in candidate_urls:
            candidate_urls.append(u)

    raw_html_chunks: List[str] = []

    def _absorb_response(resp_text: str) -> None:
        details['reachable'] = True
        if len(raw_html_chunks) < 2:
            raw_html_chunks.append(resp_text[:15000])
        chosen, phone, dm = extract_from_html(resp_text)
        if chosen:
            is_curr_generic = (not details['email']) or details['email'].startswith(GENERIC_ROLE_PREFIXES)
            is_new_personal = not chosen.startswith(GENERIC_ROLE_PREFIXES)
            if (not details['email']) or (is_curr_generic and is_new_personal):
                details['email'] = chosen
                details['email_on_site'] = True
        if phone and not details['phone']:
            details['phone'] = phone
        if dm and not details['decision_maker']:
            details['decision_maker'] = dm
        if len(collected_text_chunks) < 3:
            title_m = re.search(r"<title[^>]*>(.*?)</title>", resp_text, re.IGNORECASE | re.DOTALL)
            meta_m = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']', resp_text, re.IGNORECASE | re.DOTALL)
            head_hint = " ".join(
                re.sub(r"\s+", " ", m.group(1)).strip()
                for m in (title_m, meta_m)
                if m and m.group(1)
            ).strip()
            no_script = re.sub(r"<(?:script|style|noscript|head)\b[^>]*>.*?</(?:script|style|noscript|head)>|<!--.*?-->", " ", resp_text, flags=re.IGNORECASE | re.DOTALL)
            txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", no_script)).strip()
            combined_txt = f"{head_hint} {txt}".strip()
            if combined_txt:
                collected_text_chunks.append(combined_txt[:3500])

    waf_blocked_or_reset = False
    try:
        async with httpx.AsyncClient(timeout=5.2, follow_redirects=True, headers=headers) as client:
            async def _get_and_extract(target_url: str) -> bool:
                nonlocal waf_blocked_or_reset
                try:
                    resp = await client.get(target_url)
                    if resp.status_code == 200 and resp.text:
                        _absorb_response(resp.text)
                        return True
                    if resp.status_code in (403, 429, 503):
                        waf_blocked_or_reset = True
                except Exception:
                    waf_blocked_or_reset = True
                return False

            home_ok = await _get_and_extract(candidate_urls[0])
            has_personal = bool(details['email']) and is_personal_owner_email(details['email'], details.get('decision_maker', '')) and (details['email'].split("@", 1)[-1] not in FREE_EMAIL_DOMAINS)
            if home_ok:
                if (not has_personal or not details['decision_maker']) and len(candidate_urls) > 1:
                    await asyncio.gather(*[_get_and_extract(u) for u in candidate_urls[1:7]], return_exceptions=True)
            elif (not waf_blocked_or_reset) and len(candidate_urls) > 1:
                await asyncio.gather(*[_get_and_extract(u) for u in candidate_urls[1:3]], return_exceptions=True)
    except Exception:
        pass

    # Chrome-TLS bypass (primp) for sites that blocked httpx with 403/WAF or TLS disconnect
    if (not details['reachable']) and waf_blocked_or_reset:
        try:
            import primp as _primp
            loop_p = asyncio.get_running_loop()

            def _fetch_primp_batch():
                cl = _primp.Client(timeout=5.5, follow_redirects=True)
                out_pages = []
                for pu in candidate_urls[:4]:
                    try:
                        pr = cl.get(pu)
                        if getattr(pr, "status_code", 0) == 200 and getattr(pr, "text", ""):
                            out_pages.append(pr.text)
                    except Exception:
                        continue
                return out_pages

            primp_pages = await asyncio.wait_for(loop_p.run_in_executor(None, _fetch_primp_batch), timeout=10.0)
            for pt in primp_pages:
                _absorb_response(pt)
        except Exception:
            pass

    # JS-rendered SPA & antibot fallback via BloodBrowser (~29MB native engine)
    if (not details['reachable']) or (not details['email']):
        try:
            from core.blood_browser import blood_browser, find_blood_browser_binary
            if find_blood_browser_binary():
                bb_pages = await asyncio.wait_for(
                    blood_browser.batch_fetch_html(candidate_urls[:4], concurrency=4, timeout_ms=14000),
                    timeout=18.0,
                )
                for b_html in bb_pages:
                    if b_html and b_html.strip():
                        raw_html_chunks.append(b_html[:15000])
                        _absorb_response(b_html)
        except Exception:
            pass

    joined_all = " ".join(collected_text_chunks)
    raw_joined = " ".join(raw_html_chunks)
    sig_meta = _inspect_site_conversion_signals(raw_html=raw_joined, plain_text=joined_all, url=url)
    details['site_signals_meta'] = sig_meta
    details['company_intel'] = _extract_rich_company_intel(
        raw_html=raw_joined,
        plain_text=joined_all,
        url=url,
        company_name=details.get('company_name') or "",
        decision_maker=details.get('decision_maker') or "",
        is_restoration=require_water_icp,
    )
    details['site_text'] = joined_all[:1800]
    if (not allow_career_roles) and sig_meta.get('is_enterprise_giant'):
        details['email'] = ''
        details['email_on_site'] = False
        details['rejected_icp'] = True
        details['all_emails'] = list(all_clean_candidates)
        return details
    if require_water_icp and len(joined_all) >= 140 and not _is_relevant_trade_site(joined_all, domain=site_host):
        details['email'] = ''
        details['email_on_site'] = False
        details['rejected_icp'] = True
        details['all_emails'] = list(all_clean_candidates)
        return details

    # Built-in Apollo/Nominative waterfall: upgrade missing, generic role, or freemail addresses when a decision-maker is known
    cur_dom = details['email'].split("@", 1)[-1] if "@" in (details['email'] or "") else ""
    is_weak_or_missing = (
        (not details['email'])
        or details['email'].startswith(GENERIC_ROLE_PREFIXES)
        or (cur_dom in FREE_EMAIL_DOMAINS)
    )
    if is_weak_or_missing and details['decision_maker'] and site_host:
        try:
            from core.apollo_engine import apollo_engine
            enr = await asyncio.wait_for(
                apollo_engine.enrich_person_email(site_host, details['decision_maker'], details.get('company_name') or ''),
                timeout=6.0,
            )
            enr_em = (enr.get("email") or "").strip().lower()
            enr_dom = enr_em.split("@", 1)[-1] if "@" in enr_em else ""
            enr_is_personal = bool(enr_em) and (not enr_em.startswith(GENERIC_ROLE_PREFIXES)) and (enr_dom not in FREE_EMAIL_DOMAINS)
            if enr_em and (not details['email'] or enr_is_personal) and is_clean_lead_email(
                enr_em,
                website_domain=site_host,
                allow_career_roles=allow_career_roles,
                allow_global_tlds=allow_global_tlds,
                is_restoration=require_water_icp,
            ):
                details['email'] = enr_em
                details['email_on_site'] = False
                if enr.get("decision_maker") and not details['decision_maker']:
                    details['decision_maker'] = enr["decision_maker"]
        except Exception:
            pass

    if not details.get("pitch_angle"):
        details["pitch_angle"] = _extract_factual_site_signal(
            joined_all,
            domain=site_host,
            raw_html=raw_joined,
            is_restoration=require_water_icp,
        )

    if not details.get("decision_maker") and details.get("email"):
        em_dm_final = infer_owner_from_email(
            details["email"],
            company_name=details.get("company_name") or "",
            plain_text=joined_all,
        )
        if em_dm_final:
            details["decision_maker"] = em_dm_final

    # Conserve scarce free-tier LLM RPD strictly for genuinely ambiguous sites (missing email OR missing trade/signal proof)
    is_generic_email = (not details['email']) or details['email'].startswith(GENERIC_ROLE_PREFIXES)
    strong_trade_confirmed = require_water_icp and any(
        kw in joined_all.lower()
        for kw in ("water damage", "water mitigation", "mold remediation", "flood cleanup", "water extraction", "burst pipe", "sewage cleanup", "24/7 emergency")
    )
    need_llm_intel = (
        bool(all_clean_candidates)
        and len(joined_all) >= 180
        and (
            (is_generic_email and not strong_trade_confirmed)
            or (not details['pitch_angle'] and not strong_trade_confirmed)
        )
    )
    if need_llm_intel and collected_text_chunks:
        try:
            intel = await asyncio.wait_for(
                _extract_site_intelligence_with_llm(
                    joined_all,
                    root_url,
                    candidate_emails=all_clean_candidates,
                    icp_description=icp_description,
                    campaign_mode=campaign_mode,
                ),
                timeout=6.0,
            )
        except Exception:
            intel = {}
        if intel and intel.get("icp_fit_score", 75) < 55:
            details['email'] = ''
            details['email_on_site'] = False
            details['rejected_icp'] = True
            details['all_emails'] = list(all_clean_candidates)
            return details
        if intel.get("best_email") and is_clean_lead_email(
            intel["best_email"],
            website_domain=site_host,
            allow_career_roles=allow_career_roles,
            allow_global_tlds=allow_global_tlds,
        ):
            details['email'] = intel["best_email"]
            details['email_on_site'] = True
            is_generic_email = details['email'].startswith(GENERIC_ROLE_PREFIXES)
        owner_name = intel.get("owner_name", "")
        from core.clean_copywriter import _safe_first_name
        if owner_name and not details['decision_maker'] and len(owner_name.split()) <= 4 and _safe_first_name(owner_name):
            details['decision_maker'] = owner_name
        if intel.get("pitch_angle"):
            details['pitch_angle'] = intel["pitch_angle"]
        if intel.get("company_name") and 3 <= len(intel["company_name"]) <= 40:
            details['company_name'] = intel["company_name"]

        name_parts = [p for p in re.split(r"\s+", details['decision_maker']) if p.isalpha()]
        if is_generic_email and len(name_parts) >= 2 and site_host and "." in site_host:
            try:
                from core.nominative_enricher import find_decision_maker_email
                nom = await find_decision_maker_email(
                    first_name=name_parts[0],
                    last_name=name_parts[-1],
                    domain=site_host,
                    full_name=details['decision_maker'],
                )
                if nom.get("email") and is_clean_lead_email(
                    nom["email"],
                    website_domain=site_host,
                    allow_career_roles=allow_career_roles,
                    allow_global_tlds=allow_global_tlds,
                ):
                    details['email'] = nom["email"]
                    details['email_on_site'] = False
            except Exception:
                pass

    if all_clean_candidates and site_host:
        from core.hunter_engine import infer_domain_pattern
        details['domain_pattern'] = infer_domain_pattern(all_clean_candidates, site_host)

    if raw_html_chunks or joined_all:
        try:
            from scrapers.social_reach import detect_website_recency, extract_social_profiles_from_html
            raw_joined = " ".join(raw_html_chunks)
            details['social_profiles'] = {
                k: v for k, v in extract_social_profiles_from_html(raw_joined, base_url=root_url).items() if v
            }
            rec_audit = detect_website_recency(raw_joined, joined_all)
            details['active_90d'] = bool(rec_audit.get("active_90d"))
            details['recency_delta'] = int(rec_audit.get("recency_score_delta") or 0)
        except Exception:
            pass

    if not details.get("pitch_angle"):
        intel_facts = (details.get("company_intel") or {}).get("website_facts") or []
        if intel_facts:
            details["pitch_angle"] = "; ".join(intel_facts[:2])[:380]

    details['all_emails'] = list(all_clean_candidates)
    return details


async def evaluate_buyer_yes_no(
    company_name: str,
    domain: str,
    icp: str,
    offer: str,
    site_text: str = "",
    site_signal: str = "",
    allow_career_roles: bool = False,
) -> Tuple[bool, str]:
    """
    Fast binary YES/NO qualification check before queueing a lead:
    rejects wrong-industry software vendors, directories, and giant enterprises.
    Fails open only if offline or unconfigured so deterministic rules govern baseline safety.
    """
    if allow_career_roles or not (site_text or site_signal):
        return True, "deterministic_pass"
    from core.llm_client import llm, llm_priority
    has_llm_key = any(
        getattr(llm, k, "")
        for k in ("groq_key", "gemini_key", "openrouter_key", "zhipu_key", "openai_key", "anthropic_key", "api_key")
    )
    if not has_llm_key:
        return True, "llm_unconfigured"
    prompt = (
        f"ICP: {icp or 'Small/Midsize Service Business'}\n"
        f"Offer: {offer or 'Inbound response & missed-call capture'}\n"
        f"Candidate Company: {company_name} ({domain})\n"
        f"Observed Signal: {site_signal[:200]}\n"
        f"Site Excerpt: {(site_text or '')[:650]}\n\n"
        "Strict binary decision: Is this a real operating target buyer who matches the ICP "
        "(NOT a directory, software vendor, blog, foreign company, or enterprise chain)? "
        'Reply JSON only: {"buyer_fit": "YES" or "NO", "reason": "<under 12 words>"}'
    )
    try:
        with llm_priority("low"):
            res = await asyncio.wait_for(llm.generate_json(prompt), timeout=2.5)
        if isinstance(res, dict) and res:
            verdict = str(res.get("buyer_fit") or "").strip().upper()
            if verdict in ("NO", "FALSE", "0", "REJECT"):
                return False, f"llm_rejected:{str(res.get('reason') or 'off_icp')[:80]}"
    except Exception:
        pass
    return True, "llm_pass"


def qualify_buyer_lead(
    *,
    company_name: str,
    website: str,
    email: str,
    decision_maker: str,
    verification: Dict[str, Any],
    site_info: Optional[Dict[str, Any]] = None,
    review_count: int = 0,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: bool = True,
    strict_person_only: bool = False,
) -> Tuple[bool, str]:
    """
    Strict universal pre-queue buyer & bounce gate:
    cuts bounce rate below 2%, rejects enterprises/directories/off-topic domains,
    and enforces person-over-domain discipline (role emails restricted to verified small operators).
    """
    eff_restoration = bool(is_restoration) and (not allow_career_roles)
    em = (email or "").strip().lower()
    if not em or "@" not in em:
        return False, "missing_email"
    email_domain = em.split("@", 1)[1].strip().lower()
    parsed = urlparse(website or "")
    site_dom = (parsed.netloc or "").lower().removeprefix("www.") or ("" if email_domain in FREE_EMAIL_DOMAINS else email_domain)

    if not is_clean_lead_email(em, website_domain=site_dom, allow_career_roles=allow_career_roles, allow_global_tlds=allow_global_tlds, is_restoration=eff_restoration):
        return False, "dirty_or_offtopic_email"

    cname = (company_name or "").strip()
    if len(cname) < 3 or (eff_restoration and _is_generic_brand(cname)):
        return False, "generic_brand"
    if eff_restoration and any(fr in cname.lower() for fr in FRANCHISE_SKIP_TERMS):
        return False, "franchise_brand"

    if website and (_is_poisoned_host(website) or is_blocked_candidate_url(website, allow_global_orgs=allow_global_tlds, is_restoration=eff_restoration)):
        return False, "blocked_candidate_url"

    s_info = site_info or {}
    sig_meta = s_info.get("site_signals_meta") or {}
    c_intel = s_info.get("company_intel") or {}
    if s_info.get("rejected_icp") or (eff_restoration and sig_meta.get("is_enterprise_giant")):
        return False, "enterprise_or_rejected_icp"
    if eff_restoration and c_intel.get("has_live_answering_service"):
        return False, "already_has_247_live_answering"

    rev_cnt = int(review_count or 0)
    if eff_restoration and rev_cnt >= 600:
        return False, "large_enterprise_review_volume"

    v = verification or {}
    v_stat = str(v.get("status") or "").strip().lower()
    if (
        not v.get("mx_valid")
        or v_stat in ("invalid", "risky_unverified", "mx_only", "risky_catch_all")
        or bool(v.get("high_bounce_risk"))
        or int(v.get("confidence", 0) or 0) <= 0
    ):
        return False, f"bounce_risk:{v_stat or 'unverified'}"

    if strict_person_only:
        if not is_personal_owner_email(em, decision_maker=decision_maker):
            return False, "non_personal_business_email"
        if int(v.get("confidence", 0) or 0) < 68:
            return False, f"strict_bounce_confidence:{int(v.get('confidence', 0) or 0)}"

    is_role_addr = em.startswith(GENERIC_ROLE_PREFIXES)
    dm_clean = (decision_maker or "").strip().lower()
    is_unnamed_free = (email_domain in FREE_EMAIL_DOMAINS) and (dm_clean in ("", "owner", "team", "unknown"))

    if eff_restoration:
        if (
            is_role_addr
            and v_stat != "verified"
            and "Hostinger" in str(v.get("provider") or "")
            and rev_cnt < 5
            and dm_clean in ("", "owner", "team", "unknown")
        ):
            return False, "unverified_hostinger_role_doorway"
        if email_domain in FREE_EMAIL_DOMAINS:
            # Never auto-pass weak freemail purely because gmail/yahoo has SPF+DMARC:
            # require real site provenance (email_on_site when site_info is provided) + operator proof
            if s_info and s_info.get("email") and (s_info.get("email_on_site") is False):
                return False, "freemail_not_found_on_site"
            if is_unnamed_free and v_stat != "verified":
                has_strong_operator_proof = (
                    (bool(s_info.get("phone")) or bool(sig_meta.get("claims_247")))
                    and (5 <= rev_cnt < 300 or bool(sig_meta.get("claims_247")))
                )
                if not has_strong_operator_proof:
                    return False, "low_signal_unnamed_freemail"
        if is_role_addr and rev_cnt >= 150 and v_stat != "verified":
            return False, "role_email_large_org"
        if (is_role_addr or is_unnamed_free) and v_stat != "verified":
            if not (v_stat == "likely_valid" and v.get("has_spf") and v.get("has_dmarc")):
                return False, "unverified_role_or_freemail"

    return True, "qualified_buyer"

class LeadReplenisher:
    """
    Autonomous Lead Replenishment Engine:
    - Continuously monitors active campaign lead reservoir.
    - As inboxes warm up and daily capacity increases (44 -> 120/day),
      automatically hunts and ingests fresh DNS MX-verified contractors.
    - Zero manual CSV uploads or scraping needed from the user.
    """

    def get_uncontacted_lead_count(self, campaign_id: int = 7) -> int:
        """Returns number of uncontacted, drafted leads available in the active campaign."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT COUNT(DISTINCT l.id) as cnt
            FROM leads l
            JOIN outreach o ON l.id = o.lead_id
            WHERE l.campaign_id = ?
              AND l.status IN ('discovered', 'ready_for_outreach')
              AND o.sequence_step = 1 AND o.status = 'drafted'
              AND l.email != '' AND l.email IS NOT NULL
            """, (campaign_id,))
            row = cursor.fetchone()
            return row["cnt"] if row else 0
        finally:
            conn.close()

    def get_existing_domains(self, campaign_id: Optional[int] = None) -> set:
        """Returns set of non-free domains already in this campaign (plus globally dead/bounced/suppressed domains)."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            if campaign_id is not None:
                cursor.execute(
                    """
                    SELECT website, email FROM leads
                    WHERE campaign_id = ?
                       OR status IN ('bounced', 'unsubscribed', 'blocked_delivery')
                    """,
                    (int(campaign_id),),
                )
            else:
                cursor.execute("SELECT website, email FROM leads")
            rows = cursor.fetchall()
            cursor.execute("SELECT email FROM suppression_list")
            suppressed_rows = cursor.fetchall()
        finally:
            conn.close()

        domains = set()
        for r in rows:
            w = r["website"] or ""
            e = r["email"] or ""
            if w:
                dom = w.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0].lower()
                if dom:
                    domains.add(dom)
            if e and '@' in e:
                edom = e.split('@')[1].lower().strip()
                if edom and edom not in FREE_EMAIL_DOMAINS:
                    domains.add(edom)
        for s in suppressed_rows:
            e = s["email"] or ""
            if '@' in e:
                edom = e.split('@')[1].lower().strip()
                if edom and edom not in FREE_EMAIL_DOMAINS:
                    domains.add(edom)
        return domains

    def _get_existing_emails(self, campaign_id: Optional[int] = None) -> set:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            if campaign_id is not None:
                cursor.execute(
                    """
                    SELECT LOWER(TRIM(email)) as em FROM leads
                    WHERE email IS NOT NULL AND email != ''
                      AND (campaign_id = ? OR status IN ('bounced', 'unsubscribed', 'blocked_delivery'))
                    """,
                    (int(campaign_id),),
                )
            else:
                cursor.execute("SELECT LOWER(TRIM(email)) as em FROM leads WHERE email IS NOT NULL AND email != ''")
            emails = {r["em"] for r in cursor.fetchall()}
            cursor.execute("SELECT LOWER(TRIM(email)) as em FROM suppression_list")
            emails |= {r["em"] for r in cursor.fetchall()}
            return emails
        finally:
            conn.close()

    async def recover_orphaned_discovered_leads(self, campaign_id: int = 7) -> int:
        """Drafts Touch 1 for any valid discovered lead missing an initial outreach row so no lead sits stranded."""
        conn = get_connection()
        try:
            cur = conn.cursor()
            camp = cur.execute("SELECT name, icp_description, offer_description, strategy_json FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            from core.campaign_profile import resolve_campaign_profile
            camp_d = dict(camp) if camp else {}
            prof_o = resolve_campaign_profile(camp_d, campaign_id=campaign_id)
            camp_icp = prof_o["icp"]
            camp_offer = prof_o["offer"]
            orphans = cur.execute(
                """
                SELECT l.id, l.company_name, l.email, l.location, l.decision_maker, l.site_signal, l.website
                FROM leads l
                WHERE l.campaign_id = ?
                  AND l.status IN ('discovered', 'ready_for_outreach')
                  AND l.email IS NOT NULL AND TRIM(l.email) != ''
                  AND NOT EXISTS (SELECT 1 FROM outreach o WHERE o.lead_id = l.id AND o.sequence_step = 1)
                LIMIT 20
                """,
                (campaign_id,),
            ).fetchall()
            orphan_list = [dict(r) for r in orphans]
        finally:
            conn.close()

        recovered = 0
        if not orphan_list:
            return 0
        from core.clean_copywriter import generate_dynamic_touch1
        for idx, l in enumerate(orphan_list):
            em = (l.get("email") or "").strip().lower()
            dom = _root_domain(l.get("website") or "")
            if not is_clean_lead_email(em, website_domain=dom, allow_career_roles=prof_o["allow_career_roles"], allow_global_tlds=prof_o["allow_global_tlds"]) or is_email_suppressed(em):
                conn_u = get_connection()
                try:
                    conn_u.execute("UPDATE leads SET status = 'filtered_invalid' WHERE id = ?", (l["id"],))
                    conn_u.commit()
                finally:
                    conn_u.close()
                continue
            co = (l.get("company_name") or "").replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "").strip()
            city = (l.get("location") or "").split(",")[0].strip()
            t1 = await generate_dynamic_touch1(
                company_name=co or "your team",
                city=city,
                decision_maker=l.get("decision_maker") or ("Founder / Hiring Lead" if prof_o["is_job_search"] else "Owner"),
                lead_idx=idx,
                offer=camp_offer or None,
                icp=camp_icp or None,
                pitch_angle=l.get("site_signal") or None,
                campaign_mode=prof_o["mode"],
                strategy_json=camp_d.get("strategy_json"),
            )
            if save_outreach(l["id"], channel="email", subject=t1["subject"], body=t1["body"], step=1, angle_tag=t1.get("angle_tag")):
                recovered += 1
        if recovered:
            print(f"[LeadReplenisher] Recovered {recovered} orphaned discovered lead(s) with Touch 1 drafts.")
        return recovered

    async def replenish_leads(self, campaign_id: int = 7, target_count: int = 15) -> Dict[str, Any]:
        """
        Discovers, crawls, MX-verifies, and drafts personalized non-salesy emails
        for the target campaign's ICP & location (or US restoration metros by default).
        """
        import json as _json
        conn_c = get_connection()
        cur_c = conn_c.cursor()
        cur_c.execute("SELECT name, icp_description, offer_description, target_location, strategy_json FROM campaigns WHERE id = ?", (campaign_id,))
        camp_row = cur_c.fetchone()
        conn_c.close()

        from core.campaign_profile import resolve_campaign_profile
        camp_dict = dict(camp_row) if camp_row else {}
        profile = resolve_campaign_profile(camp_dict, campaign_id=campaign_id)
        camp_icp = profile["icp"]
        camp_offer = profile["offer"]
        camp_loc = (camp_dict.get("target_location") or "").strip()
        camp_queries = profile["search_queries"]
        discovery_channels = profile["discovery_channels"]
        hiring_signal = profile["hiring_signal"]
        is_water_damage = profile["is_restoration"]
        is_job_search = profile["is_job_search"]
        allow_career = profile["allow_career_roles"]
        allow_global = profile["allow_global_tlds"]
        strict_person_only = bool(profile.get("strict_person_email_only"))
        camp_strat_raw = camp_dict.get("strategy_json")

        existing_domains = self.get_existing_domains(campaign_id=campaign_id)
        existing_emails = self._get_existing_emails(campaign_id=campaign_id)
        from core.lookalike_engine import lookalike_engine
        lookalike_prof = lookalike_engine.build_lookalike_profile(campaign_id)
        metro_state_key = f"lead_replenish_metro_idx_{campaign_id}"
        metro_idx = int(get_system_state(metro_state_key, get_system_state("lead_replenish_metro_idx", "0") if is_water_damage else "0") or 0)

        added_leads = []
        metros_searched = []

        # Parse multi-metro campaign strings like "High-Storm US Metros (Houston, Dallas, Atlanta, Tampa, Orlando, Austin)"
        custom_metro_list = []
        loc_low = camp_loc.lower()
        single_city_mode = False
        if camp_loc and loc_low not in ("us", "usa", "united states", "nationwide", "remote", "global", "worldwide"):
            paren_match = re.search(r"\(([^)]+)\)", camp_loc)
            raw_list_str = paren_match.group(1) if paren_match else camp_loc
            comma_parts = [p.strip() for p in raw_list_str.split(",") if p.strip()]
            is_city_st = (len(comma_parts) == 2 and len(comma_parts[1]) == 2 and comma_parts[1].isalpha())
            if "(" in camp_loc or "metros" in loc_low or "us " in loc_low or (len(comma_parts) >= 2 and not is_city_st):
                metro_state_map = {c.lower(): st for c, st in TARGET_METROS}
                for cp in comma_parts:
                    cp_clean = re.sub(r"\s+[A-Z]{2}$", "", cp).strip()
                    if cp_clean:
                        custom_metro_list.append((cp_clean, metro_state_map.get(cp_clean.lower(), "")))
            else:
                single_city_mode = True
        elif camp_loc and loc_low in ("remote", "global", "worldwide"):
            single_city_mode = True
        elif is_job_search and (not camp_loc or loc_low in ("us", "usa", "united states", "nationwide", "remote", "global", "worldwide")):
            single_city_mode = True

        seen_custom = {c[0].lower() for c in custom_metro_list}
        if custom_metro_list and not is_water_damage:
            combined_metros = custom_metro_list
        else:
            combined_metros = custom_metro_list + [m for m in TARGET_METROS if m[0].lower() not in seen_custom]

        attempts = 0
        if single_city_mode:
            max_attempts_per_cycle = max(6, min(16, (int(target_count) // 5) + 4))
        else:
            max_attempts_per_cycle = min(len(combined_metros) * 2 if not is_water_damage else len(combined_metros), max(24, (int(target_count) // 4) + 12))
        start_mono = time.monotonic()
        metro_budget_sec = min(240.0, max(120.0, float(target_count) * 2.5))
        metro_deadline = start_mono + metro_budget_sec

        # 0. Hunt high-buyer-intent signals FIRST (24/7 operators, missed-call friction, active hiring, OSM)
        #    Never let slow SERP loops starve buyer-intent channels past an elapsed-time cutoff.
        async def _run_high_intent_pass():
            extra_candidates: List[Dict[str, Any]] = []
            hunt_niche = "water damage restoration" if is_water_damage else re.sub(
                r"\([^)]*\)", "", (camp_icp or (camp_queries[0] if camp_queries else "restoration"))
            ).strip()[:45]
            if single_city_mode:
                hunt_loc = camp_loc.replace(",", "").strip()
            elif custom_metro_list and not is_water_damage:
                c_hi, s_hi = combined_metros[metro_idx % len(combined_metros)]
                hunt_loc = f"{c_hi} {s_hi}".strip()
            elif combined_metros:
                c_hi, s_hi = combined_metros[metro_idx % len(combined_metros)]
                hunt_loc = f"{c_hi} {s_hi}".strip()
            else:
                hunt_loc = ""

            rem_needed = max(8, min(32, int(target_count)))
            hunter_coros = []
            try:
                from scrapers.buying_signal_hunter import hunt_buying_signal_leads
                hunter_coros.append(hunt_buying_signal_leads(hunt_niche, hunt_loc, limit=rem_needed, mode=profile["mode"]))
            except Exception as e:
                print(f"[LeadReplenisher] BuyingSignalHunter notice: {e}")

            if "hiring_intent" in discovery_channels:
                try:
                    from scrapers.intent_hunter import hunt_hiring_intent_leads
                    role_kw = re.sub(r"\([^)]*\)", "", hiring_signal or hunt_niche).strip()[:40] or ("software engineer" if is_job_search else (re.sub(r"\([^)]*\)", "", camp_icp or "hiring manager").strip()[:40] if not is_water_damage else "water damage technician"))
                    hunter_coros.append(hunt_hiring_intent_leads(role_kw, hunt_loc, limit=max(6, rem_needed), mode=profile["mode"]))
                except Exception as e:
                    print(f"[LeadReplenisher] IntentHunter notice: {e}")

            if "social_bio" in discovery_channels:
                try:
                    from scrapers.social_bio_hunter import hunt_social_bio_leads
                    bio_kw = (camp_queries[0] if camp_queries else hunt_niche) or ("founder" if is_job_search else "business")
                    hunter_coros.append(hunt_social_bio_leads(bio_kw, hunt_loc, limit=max(6, rem_needed), mode=profile["mode"]))
                except Exception as e:
                    print(f"[LeadReplenisher] SocialBioHunter notice: {e}")

            if hunt_loc:
                try:
                    from scrapers.lead_discovery import search_osm_leads
                    osm_city = re.sub(r",?\s+[A-Z]{2}$", "", hunt_loc).strip()
                    hunter_coros.append(search_osm_leads(hunt_niche, osm_city, limit=8))
                except Exception:
                    pass

            try:
                from core.apollo_engine import apollo_engine
                if apollo_engine.apollo_key:
                    hunter_coros.append(apollo_engine.search_apollo_leads(camp_icp or hunt_niche, hunt_loc, limit=rem_needed))
            except Exception as e:
                print(f"[LeadReplenisher] ApolloEngine notice: {e}")

            if (not is_water_damage) or int(target_count) >= 10 or ("blood_browser" in discovery_channels):
                async def _blood_browser_harvest_adapter():
                    try:
                        from core.blood_browser import blood_browser, find_blood_browser_binary
                        if not find_blood_browser_binary():
                            return []
                        bb = await blood_browser.harvest_unlimited_leads(
                            niche=hunt_niche,
                            location=hunt_loc or "United States",
                            target_count=min(40, max(10, rem_needed)),
                            concurrency=6,
                            verify_mx=False,
                            deep_contact_hop=True,
                            save_to_campaign_id=None,
                            sync_social=False,
                            strict_person_only=strict_person_only,
                        )
                        out_rows = []
                        for ld in bb.get("leads") or []:
                            out_rows.append({
                                "company_name": ld.get("company_name") or "",
                                "website": ld.get("website") or "",
                                "domain": ld.get("host") or "",
                                "email": ld.get("email") or "",
                                "decision_maker": ld.get("decision_maker") or "",
                                "phone": ld.get("phone") or "",
                                "location": ld.get("location") or hunt_loc,
                                "intent_signal": ld.get("site_signal") or "",
                                "source": "blood_browser_harvest",
                            })
                        return out_rows
                    except Exception:
                        return []

                hunter_coros.append(_blood_browser_harvest_adapter())

            if not hunter_coros:
                return
            try:
                hunter_batches = await asyncio.wait_for(
                    asyncio.gather(*hunter_coros, return_exceptions=True),
                    timeout=11.0,
                )
                for hb in hunter_batches:
                    if isinstance(hb, list):
                        extra_candidates.extend(hb)
            except asyncio.TimeoutError:
                print("[LeadReplenisher] Multi-channel hunters wrapped cleanly at 11s.")

            need_crawl = []
            ready_extra = []
            seen_extra_doms = set()
            for cand in extra_candidates:
                cand_email = (cand.get("email") or "").strip().lower()
                site_url = _sanitize_website_url(cand.get("website") or "")
                dom = (cand.get("domain") or site_url.replace("https://", "").replace("http://", "").split("/")[0]).lower().removeprefix("www.")
                if (not dom or any(s in dom for s in ("linkedin.com", "reddit.com", "x.com", "twitter.com", "news.ycombinator.com"))) and "@" in cand_email:
                    em_dom = cand_email.split("@", 1)[1].strip().lower()
                    if em_dom and em_dom not in FREE_EMAIL_DOMAINS:
                        dom = em_dom
                        site_url = f"https://{em_dom}"
                if dom and (dom in existing_domains or dom in seen_extra_doms):
                    continue
                if site_url and (_is_poisoned_host(site_url) or is_blocked_candidate_url(site_url, allow_global_orgs=allow_global, is_restoration=is_water_damage)):
                    continue
                if dom:
                    seen_extra_doms.add(dom)
                if cand_email and "@" in cand_email and (cand.get("source") == "apollo_api" or not site_url.startswith("http")):
                    ready_extra.append((cand, dom, {
                        "reachable": True,
                        "rejected_icp": False,
                        "email": cand_email,
                        "email_on_site": False,
                        "decision_maker": cand.get("decision_maker") or ("Founder / Hiring Lead" if is_job_search else "Owner"),
                        "company_name": cand.get("company_name") or "",
                        "phone": cand.get("phone") or "",
                        "pitch_angle": cand.get("intent_signal") or cand.get("bio_snippet") or "",
                    }))
                elif site_url.startswith("http"):
                    need_crawl.append((cand, dom, site_url))

            if need_crawl:
                extra_sem = asyncio.Semaphore(14)
                async def _crawl_extra(entry):
                    cand, dom, site_url = entry
                    async with extra_sem:
                        try:
                            info = await asyncio.wait_for(
                                fetch_site_details(
                                    site_url,
                                    require_water_icp=is_water_damage,
                                    allow_career_roles=allow_career,
                                    allow_global_tlds=allow_global,
                                    icp_description=camp_icp,
                                    campaign_mode=profile["mode"],
                                ),
                                timeout=11.0,
                            )
                            return cand, dom, info
                        except Exception:
                            return cand, dom, {}
                ready_extra.extend(await asyncio.gather(*[_crawl_extra(e) for e in need_crawl[:18]]))

            loop_hi = asyncio.get_running_loop()
            fallback_loc = hunt_loc or "United States"
            from core.hunter_engine import verify_email_sync
            pre_extra = []
            for cand, dom, s_info in ready_extra:
                if s_info.get("rejected_icp") or (is_water_damage and not s_info.get("reachable")):
                    continue
                site_url = (cand.get("website") or "").strip()
                direct_email = (s_info.get("email") or cand.get("email") or "").strip().lower()
                email_was_on_site = bool(s_info.get("email_on_site")) and (direct_email == (s_info.get("email") or "").strip().lower())
                dm_name = s_info.get("decision_maker") or ("Founder / Hiring Lead" if is_job_search else "Owner")
                phone_val = s_info.get("phone") or ""
                pitch_val = (cand.get("intent_signal") or cand.get("bio_snippet") or s_info.get("pitch_angle") or "")[:280]

                if not direct_email or "@" not in direct_email:
                    continue
                if not is_clean_lead_email(direct_email, website_domain=dom, allow_career_roles=allow_career, allow_global_tlds=allow_global, is_restoration=is_water_damage):
                    continue
                if direct_email in existing_emails or is_email_suppressed(direct_email):
                    continue
                email_dom = direct_email.split("@", 1)[1].strip().lower()
                if email_dom not in FREE_EMAIL_DOMAINS and email_dom in existing_domains:
                    continue

                cname = _strip_domain_brand((cand.get("company_name") or s_info.get("company_name") or "").strip())[:45]
                if " " not in cname or (is_water_damage and _is_generic_brand(cname)):
                    alt_c = _strip_domain_brand((s_info.get("company_name") or cand.get("company_name") or "").strip())[:45]
                    if alt_c and (not is_water_damage or not _is_generic_brand(alt_c)) and (" " in alt_c or len(alt_c) > len(cname)):
                        cname = alt_c
                if (is_water_damage and _is_generic_brand(cname)) or len(cname) < 3:
                    slug = (dom.split(".")[0] if dom else "").replace("-", " ").title()
                    cname = _normalize_trade_company_name(slug) if is_water_damage else (slug[:45] or cname)
                dm_name = s_info.get("decision_maker") or ("Founder / Hiring Lead" if is_job_search else (infer_owner_from_email(direct_email, cname, s_info.get("site_text") or "") or "Owner"))
                if len(cname) < 3 or (is_water_damage and (_is_generic_brand(cname) or any(fr in cname.lower() for fr in FRANCHISE_SKIP_TERMS))):
                    continue
                pre_extra.append((cand, dom, s_info, site_url, direct_email, dm_name, phone_val, pitch_val, email_dom, cname, email_was_on_site))

            extra_verifications = await asyncio.gather(
                *[
                    loop_hi.run_in_executor(
                        None,
                        lambda it=item: verify_email_sync(
                            it[4], None, it[10], False, it[1],
                            allow_career_roles=allow_career,
                            allow_global_tlds=allow_global,
                            is_restoration=is_water_damage,
                        ),
                    )
                    for item in pre_extra
                ],
                return_exceptions=True,
            ) if pre_extra else []

            from core.clean_copywriter import generate_dynamic_touch1
            for item, h_ver in zip(pre_extra, extra_verifications):
                if len(added_leads) >= target_count:
                    break
                if not isinstance(h_ver, dict):
                    continue
                cand, dom, s_info, site_url, direct_email, dm_name, phone_val, pitch_val, email_dom, cname, _onsite = item
                if direct_email in existing_emails or (email_dom not in FREE_EMAIL_DOMAINS and email_dom in existing_domains):
                    continue
                q_ok, _q_reason = qualify_buyer_lead(
                    company_name=cname,
                    website=site_url,
                    email=direct_email,
                    decision_maker=dm_name,
                    verification=h_ver,
                    site_info=s_info,
                    review_count=int(cand.get("review_count") or 0),
                    allow_career_roles=allow_career,
                    allow_global_tlds=allow_global,
                    is_restoration=is_water_damage,
                    strict_person_only=strict_person_only,
                )
                if not q_ok:
                    continue
                if (not pitch_val) and s_info.get("site_text"):
                    yes_ok, _ = await evaluate_buyer_yes_no(
                        cname,
                        dom or email_dom,
                        camp_icp,
                        camp_offer,
                        site_text=s_info.get("site_text") or "",
                        site_signal=pitch_val,
                        allow_career_roles=allow_career,
                    )
                    if not yes_ok:
                        continue

                merged_social = dict(cand.get("social_profiles") or {})
                for sk, sv in (s_info.get("social_profiles") or {}).items():
                    if sv and not merged_social.get(sk):
                        merged_social[sk] = sv
                is_90d = bool(cand.get("active_90d") or s_info.get("active_90d"))
                rec_d = int(s_info.get("recency_delta") or 0)
                c_intel = dict(s_info.get("company_intel") or {})
                twin_delta, twin_reason, twin_skip = lookalike_engine.score_lookalike_match(
                    company_name=cname,
                    email=direct_email,
                    decision_maker=dm_name,
                    review_count=int(cand.get("review_count") or 0),
                    company_intel=c_intel,
                    site_signals_meta=s_info.get("site_signals_meta"),
                    profile=lookalike_prof,
                )
                if twin_skip and not allow_career:
                    continue
                if twin_reason:
                    c_intel["lookalike_reason"] = twin_reason
                base_score = _score_lead_priority(
                    direct_email,
                    dm_name,
                    pitch_val,
                    source=cand.get("source") or "buying_signal",
                    phone=phone_val,
                    recency_delta=rec_d,
                    has_social=bool(merged_social),
                    active_90d=is_90d,
                    review_count=int(cand.get("review_count") or 0),
                )
                base_score = max(30.0, min(100.0, base_score + twin_delta))
                if h_ver["confidence"] >= 85:
                    base_score = min(100.0, base_score + 4.0)

                lead_rec = {
                    "company_name": cname,
                    "location": fallback_loc,
                    "city": fallback_loc.split(",")[0].strip(),
                    "state": fallback_loc.split(",")[1].strip() if "," in fallback_loc else "",
                    "website": site_url,
                    "email": direct_email,
                    "phone": phone_val,
                    "decision_maker": dm_name,
                    "site_signal": pitch_val,
                    "company_intel": c_intel,
                    "social_profiles": merged_social,
                    "email_confidence": h_ver.get("confidence", 0),
                    "email_verification_status": h_ver.get("status", ""),
                    "domain_pattern": s_info.get("domain_pattern", ""),
                    "lead_score": round(base_score, 1),
                }
                lid = save_lead(campaign_id, lead_rec)
                if dom:
                    existing_domains.add(dom)
                if email_dom not in FREE_EMAIL_DOMAINS:
                    existing_domains.add(email_dom)
                existing_emails.add(direct_email)

                t1 = await generate_dynamic_touch1(
                    company_name=cname,
                    city=lead_rec["city"],
                    decision_maker=dm_name,
                    lead_idx=len(added_leads),
                    offer=camp_offer or None,
                    icp=camp_icp or None,
                    pitch_angle=pitch_val or None,
                    campaign_mode=profile["mode"],
                    strategy_json=camp_strat_raw,
                    company_intel=c_intel,
                )
                if save_outreach(lid, channel="email", subject=t1["subject"], body=t1["body"], step=1, angle_tag=t1.get("angle_tag")):
                    added_leads.append(lead_rec)
                    print(f"[LeadReplenisher] Multi-channel ({cand.get('source')}) verified & drafted: {cname} ({direct_email}) [score={lead_rec['lead_score']}]")

        await _run_high_intent_pass()
        serp_dead_streak = 0

        while len(added_leads) < target_count and attempts < max_attempts_per_cycle:
            if time.monotonic() >= metro_deadline:
                print(f"[LeadReplenisher] Soft metro budget reached ({int(time.monotonic() - start_mono)}s); wrapping cleanly at metro_idx={metro_idx}.")
                break
            if attempts > 0:
                await asyncio.sleep(0.2)

            batch_metros = []
            if single_city_mode:
                c0, s0 = camp_loc.split(",")[0].strip(), (camp_loc.split(",")[1].strip() if "," in camp_loc else "")
                batch_metros.append((c0, s0, camp_loc, attempts % 8))
                attempts += 1
            else:
                for _ in range(5):
                    if attempts >= max_attempts_per_cycle:
                        break
                    c_m, s_m = combined_metros[metro_idx % len(combined_metros)]
                    fl_m = f"{c_m}, {s_m}".strip(", ")
                    p_m = (metro_idx // max(1, len(combined_metros))) % 14
                    metro_idx += 1
                    attempts += 1
                    metros_searched.append(fl_m)
                    batch_metros.append((c_m, s_m, fl_m, p_m))
                set_system_state(metro_state_key, str(metro_idx))

            def _build_queries(c_val: str, s_val: str, full_l: str, p_val: int) -> List[str]:
                loc_clean = "" if full_l.lower() in ("remote", "global", "worldwide", "united states", "usa", "us") else full_l
                if is_job_search:
                    base_terms = camp_queries[:6] if camp_queries else [camp_icp]
                    suffixes = (
                        "careers founders team email",
                        "engineering hiring contact",
                        "join our team engineering apply",
                        "CTO founder email about",
                        "software engineering internship contact",
                        "jobs tech stack contact",
                    )
                    suffix = suffixes[p_val % len(suffixes)]
                    t_a = base_terms[p_val % len(base_terms)]
                    t_b = base_terms[(p_val + 1) % len(base_terms)]
                    q_list = [f"{t_a} {loc_clean} {suffix}".strip()]
                    if t_b != t_a:
                        q_list.append(f"{t_b} {loc_clean} {suffixes[(p_val + 2) % len(suffixes)]}".strip())
                    else:
                        q_list.append(f"{t_a} {loc_clean} {suffixes[(p_val + 3) % len(suffixes)]}".strip())
                    return q_list
                if not is_water_damage:
                    base_terms = camp_queries[:6] if camp_queries else [camp_icp]
                    b2b_suffixes = (
                        "contact us",
                        "about us founder email",
                        "pricing team contact",
                        "leadership sales inquiry",
                        "book a demo contact",
                        "case studies team",
                    )
                    s_a = b2b_suffixes[p_val % len(b2b_suffixes)]
                    t_a = base_terms[p_val % len(base_terms)]
                    t_b = base_terms[(p_val + 1) % len(base_terms)]
                    q_list = [f"{t_a} {loc_clean} {s_a}".strip()]
                    if t_b != t_a:
                        q_list.append(f"{t_b} {loc_clean} {b2b_suffixes[(p_val + 2) % len(b2b_suffixes)]}".strip())
                    else:
                        q_list.append(f"{t_a} {loc_clean} {b2b_suffixes[(p_val + 3) % len(b2b_suffixes)]}".strip())
                    return q_list
                qsets = [
                    [
                        f'water damage restoration company {c_val} {s_val} contact',
                        f'licensed water mitigation contractor {c_val} {s_val}',
                    ],
                    [
                        f'flood cleanup mold remediation {c_val} {s_val} contact',
                        f'24/7 water extraction restoration contractor {c_val} {s_val}',
                    ],
                    [
                        f'water mitigation dry out contractor {c_val} {s_val} email',
                        f'independent water damage restoration {c_val} {s_val}',
                    ],
                    [
                        f'residential water damage repair {c_val} {s_val} contact',
                        f'emergency flood restoration company {c_val} {s_val}',
                    ],
                    [
                        f'water damage restoration {c_val} {s_val} ("@gmail.com" OR "info@" OR "contact@")',
                        f'flood damage dry out specialist {c_val} {s_val} contact',
                    ],
                    [
                        f'sewage backup cleanup restoration {c_val} {s_val} contact',
                        f'storm flood restoration company {c_val} {s_val}',
                    ],
                    [
                        f'crawl space mold remediation {c_val} {s_val} contact',
                        f'basement waterproofing contractor {c_val} {s_val}',
                    ],
                    [
                        f'fire and water damage restoration {c_val} {s_val} contact',
                        f'independent emergency restoration company {c_val} {s_val}',
                    ],
                    [
                        f'burst pipe water cleanup {c_val} {s_val} contact',
                        f'basement flood cleanup contractor {c_val} {s_val}',
                    ],
                    [
                        f'sump pump failure water removal {c_val} {s_val}',
                        f'crawl space encapsulation {c_val} {s_val} contact',
                    ],
                    [
                        f'structural drying dehumidification company {c_val} {s_val}',
                        f'family owned restoration contractor {c_val} {s_val}',
                    ],
                    [
                        f'iicrc certified water damage {c_val} {s_val} contact',
                        f'black mold removal specialist {c_val} {s_val}',
                    ],
                    [
                        f'slab leak water extraction {c_val} {s_val} contact',
                        f'emergency dry out service {c_val} {s_val}',
                    ],
                    [
                        f'smoke fire flood restoration {c_val} {s_val} email',
                        f'local disaster restoration company {c_val} {s_val}',
                    ],
                ]
                return qsets[p_val % len(qsets)]

            for c_val, s_val, fl_val, _ in batch_metros:
                if fl_val not in metros_searched:
                    metros_searched.append(fl_val)
                print(f"[LeadReplenisher] Hunting targets in {fl_val} (ICP: {camp_icp or 'restoration'})...")

            loop = asyncio.get_running_loop()
            search_entries = []
            maps_queries = []
            for c_val, s_val, fl_val, p_val in batch_metros:
                q_list = _build_queries(c_val, s_val, fl_val, p_val)
                if q_list:
                    search_entries.append((c_val, s_val, fl_val, q_list[0]))
                if is_water_damage:
                    maps_qset = (
                        f"24/7 water damage restoration {c_val} {s_val}".strip(),
                        f"emergency flood cleanup water extraction {c_val} {s_val}".strip(),
                        f"24 hour emergency plumber burst pipe {c_val} {s_val}".strip(),
                        f"mold remediation water damage contractor {c_val} {s_val}".strip(),
                        f"sewage backup emergency restoration {c_val} {s_val}".strip(),
                        f"fire and water damage restoration {c_val} {s_val}".strip(),
                        f"structural drying flood restoration {c_val} {s_val}".strip(),
                        f"emergency leak repair plumbing {c_val} {s_val}".strip(),
                    )
                    maps_q = maps_qset[p_val % len(maps_qset)]
                else:
                    raw_q = (camp_queries[p_val % len(camp_queries)] if camp_queries else camp_icp) or "contractor"
                    clean_q = re.sub(r"[^a-zA-Z0-9 ]+", " ", raw_q).strip()[:40] or "contractor"
                    maps_q = f"{clean_q} {c_val} {s_val}".strip()
                maps_queries.append({"query": maps_q, "city": c_val, "state": s_val, "full_loc": fl_val})

            search_sem = asyncio.Semaphore(min(5, max(2, int(target_count) // 20)))

            async def _throttled_search(q_str: str):
                async with search_sem:
                    try:
                        res_q = await asyncio.wait_for(loop.run_in_executor(None, _ddg_search, q_str, 30), timeout=8.0)
                    except Exception:
                        res_q = []
                    await asyncio.sleep(0.15)
                    return res_q

            is_us_local_or_b2b = (not is_job_search) and (not allow_global) and (camp_loc.lower() not in ("remote", "global", "worldwide"))
            use_maps = is_water_damage or is_us_local_or_b2b or ("google_maps" in discovery_channels and not is_job_search)
            candidate_sites = []
            candidate_meta: Dict[str, Dict[str, Any]] = {}
            seen_batch_domains = set()

            # 1. Prioritize real business directories (Google Maps Playwright + BBB + OpenStreetMap) before HTML SERP
            maps_candidates = []
            if use_maps:
                maps_timeout = min(65.0, max(35.0, float(len(maps_queries) * 8)))
                maps_candidates = await search_google_maps_contractors(
                    maps_queries,
                    existing_domains=existing_domains,
                    max_total=min(80, max(30, int(target_count))),
                    timeout_sec=maps_timeout,
                    allow_global_tlds=allow_global,
                    require_water_icp=is_water_damage,
                )
            if not isinstance(maps_candidates, list):
                maps_candidates = []

            for mc in maps_candidates:
                href = (mc.get("website") or "").strip()
                dom = (mc.get("domain") or "").strip().lower()
                clean_name = (mc.get("company_name") or "").strip()
                if not href or not dom or not clean_name:
                    continue
                if dom in existing_domains or dom in seen_batch_domains or _is_poisoned_host(href) or is_blocked_candidate_url(href, allow_global_orgs=allow_global, is_restoration=is_water_damage):
                    continue
                seen_batch_domains.add(dom)
                candidate_meta[dom] = {
                    "phone": mc.get("phone") or "",
                    "source": "google_maps",
                    "review_count": int(mc.get("review_count") or 0),
                    "rating": float(mc.get("rating") or 0.0),
                }
                candidate_sites.append((href, dom, clean_name, mc.get("city") or "", mc.get("state") or "", mc.get("location") or "", ""))

            # 2. Free BBB + OpenStreetMap directory backfill before touching Yahoo/Bing HTML SERP
            if (not allow_global) and (not is_job_search) and len(candidate_sites) < 20 and batch_metros and time.monotonic() < start_mono + (metro_budget_sec * 0.85):
                bbb_niche = "water damage restoration" if is_water_damage else (re.sub(r"\([^)]*\)", "", (camp_queries[0] if camp_queries else camp_icp) or "business").strip()[:40] or "business")
                bbb_batches = await asyncio.gather(
                    *[
                        search_bbb_contractors(
                            bbb_niche, bc, bs,
                            existing_domains=existing_domains | seen_batch_domains,
                            limit=10,
                            timeout_sec=12.0,
                            require_trade_match=is_water_damage,
                        )
                        for bc, bs, _bfl, _ in batch_metros[:3]
                    ],
                    return_exceptions=True,
                )
                for (bc, bs, bfl, _), bbb_hits in zip(batch_metros[:3], bbb_batches):
                    if not isinstance(bbb_hits, list) or len(candidate_sites) >= 40:
                        continue
                    for bh in bbb_hits:
                        dom = (bh.get("domain") or "").strip().lower()
                        href = (bh.get("website") or "").strip()
                        clean_name = (bh.get("company_name") or "").strip()
                        if not dom or not href or not clean_name or dom in seen_batch_domains or dom in existing_domains:
                            continue
                        seen_batch_domains.add(dom)
                        candidate_meta[dom] = {"phone": bh.get("phone") or "", "source": "bbb_verified", "review_count": 0}
                        candidate_sites.append((href, dom, clean_name, bh.get("city") or bc, bh.get("state") or bs, bh.get("location") or bfl, ""))
                if len(candidate_sites) < 20:
                    try:
                        from scrapers.lead_discovery import search_osm_leads
                        osm_batches = await asyncio.gather(
                            *[search_osm_leads(bbb_niche, f"{oc}, {os_st}", limit=6, allow_global=allow_global) for oc, os_st, _, _ in batch_metros[:2]],
                            return_exceptions=True,
                        )
                        for ob, (oc, os_st, ofl, _) in zip(osm_batches, batch_metros[:2]):
                            if not isinstance(ob, list):
                                continue
                            for ol in ob:
                                href = _sanitize_website_url(ol.get("website") or "")
                                dom = urlparse(href).netloc.lower().removeprefix("www.")
                                clean_name = _clean_brand(ol.get("company_name") or "", dom.split(".")[0] if dom else "")
                                if not dom or not href or not clean_name or dom in seen_batch_domains or dom in existing_domains:
                                    continue
                                seen_batch_domains.add(dom)
                                candidate_meta[dom] = {"phone": ol.get("phone") or "", "source": "openstreetmap", "review_count": 0}
                                candidate_sites.append((href, dom, clean_name, oc, os_st, ofl, ""))
                    except Exception:
                        pass

            # 2b. Fast offline/API QLever B2B index backfill across US/UK/CA/AU even when allow_global=True
            if (not is_water_damage) and (not is_job_search) and len(candidate_sites) < 25 and time.monotonic() < start_mono + (metro_budget_sec * 0.85):
                try:
                    from scrapers.lead_discovery import search_qlever_businesses
                    ql_rows = await search_qlever_businesses(
                        limit=min(360, max(80, int(target_count) * 4)),
                        allow_global=allow_global,
                        offset=((metro_idx * 250) % 24000),
                    )
                    for ql in ql_rows or []:
                        href = _sanitize_website_url(ql.get("website") or "")
                        dom = urlparse(href).netloc.lower().removeprefix("www.")
                        clean_name = _clean_brand(ql.get("company_name") or "", dom.split(".")[0] if dom else "")
                        if not dom or not href or not clean_name or dom in seen_batch_domains or dom in existing_domains:
                            continue
                        seen_batch_domains.add(dom)
                        candidate_meta[dom] = {"phone": ql.get("phone") or "", "source": "osm_qlever", "review_count": 0}
                        q_loc = ql.get("location") or "United States"
                        q_city = q_loc.split(",")[0].strip() if "," in q_loc else ""
                        q_state = q_loc.split(",", 1)[1].strip() if "," in q_loc else ""
                        candidate_sites.append((href, dom, clean_name, q_city, q_state, q_loc, ""))
                        if len(candidate_sites) >= max(45, int(target_count) * 2):
                            break
                except Exception:
                    pass

            # 3. Only hit Yahoo/Bing HTML SERP when real directories aren't applicable or yielded < 8 candidates
            need_html_serp = (not use_maps) or (len(candidate_sites) < 8 and serp_dead_streak < 1)
            serp_coros = [_throttled_search(q) for _, _, _, q in search_entries] if need_html_serp else []
            search_batches = await asyncio.gather(*serp_coros, return_exceptions=True) if serp_coros else []
            if not isinstance(search_batches, list):
                search_batches = []
            if serp_coros:
                any_serp_hits = any(isinstance(b, list) and len(b) > 0 for b in search_batches)
                serp_dead_streak = 0 if any_serp_hits else (serp_dead_streak + 1)

            for (city, state, full_loc, _q), batch in zip(search_entries, search_batches):
                if not isinstance(batch, list):
                    continue
                for r in batch:
                    href = _sanitize_website_url(r.get('href') or '')
                    title = (r.get('title') or '').strip()
                    if not href or not title:
                        continue

                    href_lower = href.lower()
                    if 'bing.com/aclick' in href_lower or 'googleadservices.com' in href_lower:
                        continue
                    if any(seg in href_lower for seg in ('/blog/', '/blogs/', '/article/', '/articles/', '/news/', 'kin.com/')):
                        continue
                    if _is_poisoned_host(href) or is_blocked_candidate_url(href, allow_global_orgs=allow_global, is_restoration=is_water_damage):
                        continue

                    domain = href.replace('https://', '').replace('http://', '').split('/')[0].lower().removeprefix('www.')
                    if not domain or domain in existing_domains or domain in seen_batch_domains:
                        continue

                    clean_dom_no_tld = domain.split('.')[0]
                    clean_name = _clean_brand(title, clean_dom_no_tld)
                    if len(clean_name) < 3 or _is_generic_brand(clean_name):
                        continue

                    snippet_emails = [
                        em.lower().strip().rstrip('.,;:!?')
                        for em in EMAIL_REGEX.findall(r.get('body') or '')
                        if is_clean_lead_email(
                            em.lower().strip().rstrip('.,;:!?'),
                            website_domain=domain,
                            allow_career_roles=allow_career,
                            allow_global_tlds=allow_global,
                            is_restoration=is_water_damage,
                        )
                    ]

                    seen_batch_domains.add(domain)
                    candidate_meta[domain] = {"phone": "", "source": "web_serp", "review_count": 0}
                    candidate_sites.append((href, domain, clean_name, city, state, full_loc, snippet_emails[0] if snippet_emails else ""))

            # Crawl candidate websites concurrently with per-site timeouts scaled to target volume
            crawl_sem = asyncio.Semaphore(min(20, max(12, int(target_count) // 2)))

            async def _crawl_one(item):
                href, domain, clean_name, c_m, s_m, fl_m, snip_em = item
                async with crawl_sem:
                    try:
                        info = await asyncio.wait_for(
                            fetch_site_details(
                                href,
                                require_water_icp=is_water_damage,
                                allow_career_roles=allow_career,
                                allow_global_tlds=allow_global,
                                icp_description=camp_icp,
                                campaign_mode=profile["mode"],
                            ),
                            timeout=22.0,
                        )
                        return href, domain, clean_name, c_m, s_m, fl_m, info
                    except Exception:
                        return href, domain, clean_name, c_m, s_m, fl_m, {}

            crawled_batch = []
            if candidate_sites:
                crawled_batch = await asyncio.gather(*[_crawl_one(c) for c in candidate_sites[:56]])

            # Own-Apollo Chromium rescue for 403-blocked or JS-rendered sites that returned no static email
            pw_rescue_urls = [
                href
                for href, domain, _cn, _c, _s, _fl, s_info in crawled_batch
                if not s_info.get("rejected_icp")
                and (not s_info.get("reachable") or not (s_info.get("email") or "").strip())
            ][:20]
            if pw_rescue_urls and time.monotonic() < metro_deadline - 10.0:
                try:
                    from core.apollo_engine import apollo_engine
                    pw_map = await apollo_engine.playwright_extract_contacts_batch(
                        pw_rescue_urls,
                        require_water_icp=is_water_damage,
                        allow_career_roles=allow_career,
                        allow_global_tlds=allow_global,
                        timeout_sec=40.0,
                    )
                    updated_batch = []
                    for entry in crawled_batch:
                        href, domain, clean_name, city, state, full_loc, site_info = entry
                        pw_rec = pw_map.get(href)
                        if pw_rec and pw_rec.get("reachable"):
                            site_info = dict(site_info or {})
                            site_info["reachable"] = True
                            if pw_rec.get("email") and not site_info.get("email"):
                                site_info["email"] = pw_rec["email"]
                                site_info["email_on_site"] = True
                            if pw_rec.get("phone") and not site_info.get("phone"):
                                site_info["phone"] = pw_rec["phone"]
                            if pw_rec.get("decision_maker") and not site_info.get("decision_maker"):
                                site_info["decision_maker"] = pw_rec["decision_maker"]
                            if pw_rec.get("company_name") and not site_info.get("company_name"):
                                site_info["company_name"] = pw_rec["company_name"]
                            if pw_rec.get("social_profiles"):
                                merged_pw_sp = dict(site_info.get("social_profiles") or {})
                                for sk, sv in pw_rec["social_profiles"].items():
                                    if sv and not merged_pw_sp.get(sk):
                                        merged_pw_sp[sk] = sv
                                site_info["social_profiles"] = merged_pw_sp
                            if pw_rec.get("active_90d"):
                                site_info["active_90d"] = True
                            if pw_rec.get("recency_delta") and not site_info.get("recency_delta"):
                                site_info["recency_delta"] = pw_rec["recency_delta"]
                            if pw_rec.get("text"):
                                pw_intel = _extract_rich_company_intel(
                                    plain_text=pw_rec["text"],
                                    url=href,
                                    company_name=site_info.get("company_name") or clean_name,
                                    decision_maker=site_info.get("decision_maker") or "",
                                    is_restoration=is_water_damage,
                                )
                                if pw_intel and (not site_info.get("company_intel") or not (site_info.get("company_intel") or {}).get("website_facts")):
                                    site_info["company_intel"] = pw_intel
                                if not site_info.get("pitch_angle") and pw_intel.get("website_facts"):
                                    site_info["pitch_angle"] = "; ".join(pw_intel["website_facts"][:2])[:380]
                            if is_water_damage and pw_rec.get("text") and len(pw_rec["text"]) >= 140:
                                if not _is_relevant_trade_site(pw_rec["text"], domain=domain, title=pw_rec.get("company_name") or clean_name):
                                    site_info["email"] = ""
                                    site_info["email_on_site"] = False
                                    site_info["rejected_icp"] = True
                        cur_pw_em = (site_info.get("email") or "").strip().lower()
                        cur_pw_dom = cur_pw_em.split("@", 1)[-1] if "@" in cur_pw_em else ""
                        pw_weak_em = (not cur_pw_em) or cur_pw_em.startswith(GENERIC_ROLE_PREFIXES) or (cur_pw_dom in FREE_EMAIL_DOMAINS)
                        if (not site_info.get("rejected_icp")) and pw_weak_em and site_info.get("decision_maker"):
                            try:
                                enr = await asyncio.wait_for(
                                    apollo_engine.enrich_person_email(domain, site_info["decision_maker"], clean_name),
                                    timeout=5.0,
                                )
                                enr_pw = (enr.get("email") or "").strip().lower()
                                enr_pw_dom = enr_pw.split("@", 1)[-1] if "@" in enr_pw else ""
                                enr_pw_personal = bool(enr_pw) and (not enr_pw.startswith(GENERIC_ROLE_PREFIXES)) and (enr_pw_dom not in FREE_EMAIL_DOMAINS)
                                if enr_pw and (not cur_pw_em or enr_pw_personal) and is_clean_lead_email(
                                    enr_pw, website_domain=domain, allow_career_roles=allow_career, allow_global_tlds=allow_global, is_restoration=is_water_damage
                                ):
                                    site_info["email"] = enr_pw
                                    site_info["email_on_site"] = False
                            except Exception:
                                pass
                        updated_batch.append((href, domain, clean_name, city, state, full_loc, site_info))
                    crawled_batch = updated_batch
                except Exception as pw_exc:
                    print(f"[LeadReplenisher] Playwright rescue batch notice: {pw_exc}")

            from core.hunter_engine import verify_email_sync
            pre_serp = []
            for href, domain, clean_name, city, state, full_loc, site_info in crawled_batch:
                email = (site_info.get('email') or '').strip().lower()
                if not email or '@' not in email or site_info.get('rejected_icp'):
                    continue
                if not is_clean_lead_email(email, website_domain=domain, allow_career_roles=allow_career, allow_global_tlds=allow_global, is_restoration=is_water_damage):
                    continue
                if email in existing_emails or is_email_suppressed(email):
                    continue
                email_domain = email.split('@')[1].strip().lower()
                if email_domain not in FREE_EMAIL_DOMAINS and email_domain in existing_domains:
                    continue
                llm_co = _normalize_trade_company_name(site_info.get('company_name') or "")
                clean_name = _normalize_trade_company_name(clean_name)
                if llm_co and 5 <= len(llm_co) <= 38 and (not is_water_damage or not _is_generic_brand(llm_co)):
                    # Only replace a clean multi-word Maps brand with an equal/better multi-word brand
                    if " " not in clean_name or (" " in llm_co and len(llm_co) >= len(clean_name) - 3):
                        clean_name = llm_co
                if len(clean_name) < 3 or (is_water_damage and (_is_generic_brand(clean_name) or any(fr in clean_name.lower() for fr in FRANCHISE_SKIP_TERMS))):
                    continue
                pre_serp.append((href, domain, clean_name, city, state, full_loc, site_info, email, email_domain))

            serp_verifications = await asyncio.gather(
                *[
                    loop.run_in_executor(
                        None,
                        lambda en=entry: verify_email_sync(
                            en[7], None, bool(en[6].get('email_on_site')), False, en[1],
                            allow_career_roles=allow_career,
                            allow_global_tlds=allow_global,
                            is_restoration=is_water_damage,
                        ),
                    )
                    for entry in pre_serp
                ],
                return_exceptions=True,
            ) if pre_serp else []

            valid_serp_batch = []
            for entry, h_ver in zip(pre_serp, serp_verifications):
                if len(added_leads) + len(valid_serp_batch) >= target_count:
                    break
                if not isinstance(h_ver, dict):
                    continue
                href, domain, clean_name, city, state, full_loc, site_info, email, email_domain = entry
                if email in existing_emails or (email_domain not in FREE_EMAIL_DOMAINS and email_domain in existing_domains):
                    continue
                meta = candidate_meta.get(domain, {})
                phone = site_info.get('phone') or meta.get('phone') or ""
                dm = site_info.get('decision_maker') or ("Hiring Team" if is_job_search else (infer_owner_from_email(email, clean_name, site_info.get("site_text") or "") or "Owner"))
                pitch_angle = site_info.get('pitch_angle') or ""
                rev_count = int(meta.get("review_count") or 0)
                q_ok, _q_reason = qualify_buyer_lead(
                    company_name=clean_name,
                    website=href,
                    email=email,
                    decision_maker=dm,
                    verification=h_ver,
                    site_info=site_info,
                    review_count=rev_count,
                    allow_career_roles=allow_career,
                    allow_global_tlds=allow_global,
                    is_restoration=is_water_damage,
                    strict_person_only=strict_person_only,
                )
                if not q_ok:
                    continue
                if (not pitch_angle) and site_info.get("site_text"):
                    site_low_v = (site_info.get("site_text") or "").lower()
                    clear_trade_v = is_water_damage and any(kw in site_low_v for kw in ("water damage", "water mitigation", "mold remediation", "flood cleanup", "water extraction", "burst pipe", "sewage cleanup"))
                    if not clear_trade_v:
                        yes_ok, _ = await evaluate_buyer_yes_no(
                            clean_name,
                            domain or email_domain,
                            camp_icp,
                            camp_offer,
                            site_text=site_info.get("site_text") or "",
                            site_signal=pitch_angle,
                            allow_career_roles=allow_career,
                        )
                        if not yes_ok:
                            continue

                social_sp = {k: v for k, v in (site_info.get("social_profiles") or {}).items() if v}
                c_intel = dict(site_info.get("company_intel") or {})
                twin_delta, twin_reason, twin_skip = lookalike_engine.score_lookalike_match(
                    company_name=clean_name,
                    email=email,
                    decision_maker=dm,
                    review_count=rev_count,
                    company_intel=c_intel,
                    site_signals_meta=site_info.get("site_signals_meta"),
                    profile=lookalike_prof,
                )
                if twin_skip and not allow_career:
                    continue
                if twin_reason:
                    c_intel["lookalike_reason"] = twin_reason
                base_score = _score_lead_priority(
                    email,
                    dm,
                    pitch_angle,
                    source=meta.get("source") or "web_serp",
                    phone=phone,
                    recency_delta=int(site_info.get("recency_delta") or 0),
                    has_social=bool(social_sp),
                    active_90d=bool(site_info.get("active_90d")),
                    review_count=rev_count,
                )
                base_score = max(30.0, min(100.0, base_score + twin_delta))
                if h_ver["confidence"] >= 85:
                    base_score = min(100.0, base_score + 4.0)

                lead_data = {
                    'company_name': clean_name,
                    'location': full_loc,
                    'city': city,
                    'state': state,
                    'website': href,
                    'email': email,
                    'phone': phone,
                    'decision_maker': dm,
                    'site_signal': pitch_angle,
                    'company_intel': c_intel,
                    'social_profiles': social_sp,
                    'email_confidence': h_ver.get("confidence", 0),
                    'email_verification_status': h_ver.get("status", ""),
                    'domain_pattern': site_info.get("domain_pattern", ""),
                    'lead_score': round(base_score, 1),
                }
                existing_domains.add(domain)
                if email_domain not in FREE_EMAIL_DOMAINS:
                    existing_domains.add(email_domain)
                existing_emails.add(email)
                valid_serp_batch.append((lead_data, clean_name, city, dm, pitch_angle, c_intel))

            if valid_serp_batch:
                import core.clean_copywriter as _cc_mod
                try:
                    angle_cursor = int(get_system_state("touch1_angle_cursor", "0") or 0)
                except Exception:
                    angle_cursor = 0

                use_batch_writer = getattr(_cc_mod.generate_dynamic_touch1, "_is_real_touch1_fn", False)
                if use_batch_writer:
                    batch_specs = [
                        {
                            "company_name": c_nm.replace(" Inc.", "").replace(" LLC", "").replace(" Co.", ""),
                            "city": c_city,
                            "decision_maker": c_dm,
                            "pitch_angle": c_pa or None,
                            "company_intel": c_in,
                        }
                        for _ld, c_nm, c_city, c_dm, c_pa, c_in in valid_serp_batch
                    ]
                    batch_t1s = await _cc_mod.generate_touch1_batch(
                        batch_specs,
                        offer=camp_offer or None,
                        icp=camp_icp or None,
                        campaign_mode=profile["mode"],
                        strategy_json=camp_strat_raw,
                        base_idx=angle_cursor,
                    )
                    drafted_serp = [(it[0], t1_res) for it, t1_res in zip(valid_serp_batch, batch_t1s)]
                else:
                    t1_sem = asyncio.Semaphore(min(10, max(4, int(target_count) // 6)))

                    async def _draft_one(item, idx_val: int):
                        lead_data, c_nm, c_city, c_dm, c_pa, _c_in = item
                        clean_company = c_nm.replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "")
                        async with t1_sem:
                            t1 = await _cc_mod.generate_dynamic_touch1(
                                company_name=clean_company,
                                city=c_city,
                                decision_maker=c_dm,
                                lead_idx=idx_val,
                                offer=camp_offer or None,
                                icp=camp_icp or None,
                                pitch_angle=c_pa or None,
                                campaign_mode=profile["mode"],
                                strategy_json=camp_strat_raw,
                            )
                        return lead_data, t1

                    drafted_serp = await asyncio.gather(
                        *[_draft_one(it, angle_cursor + i) for i, it in enumerate(valid_serp_batch)],
                        return_exceptions=True,
                    )
                set_system_state("touch1_angle_cursor", str((angle_cursor + len(valid_serp_batch)) % 1000))
                for dr in drafted_serp:
                    if not isinstance(dr, tuple):
                        continue
                    lead_data, t1 = dr
                    lead_id = save_lead(campaign_id, lead_data)
                    outreach_id = save_outreach(
                        lead_id,
                        channel="email",
                        subject=t1["subject"],
                        body=t1["body"],
                        step=1,
                        angle_tag=t1.get("angle_tag"),
                    )
                    if outreach_id:
                        added_leads.append(lead_data)
                        print(f"[LeadReplenisher] Verified & drafted lead: {lead_data['company_name']} ({lead_data['email']}) in {lead_data['city']}")

        # Save next metro index for progressive coverage
        set_system_state(metro_state_key, str(metro_idx))

        if added_leads:
            print(f"[LeadReplenisher] Successfully replenished {len(added_leads)} leads across: {', '.join(metros_searched)}")

        return {
            "added": len(added_leads),
            "metros_searched": metros_searched,
            "total_reservoir": self.get_uncontacted_lead_count(campaign_id)
        }

    async def ensure_lead_buffer(self, campaign_id: int = 7, min_buffer: int = 20, batch_size: int = 20) -> Dict[str, Any]:
        """Recovers any orphaned discovered leads, checks buffer, and triggers replenishment if below target."""
        await self.recover_orphaned_discovered_leads(campaign_id=campaign_id)
        current_cnt = self.get_uncontacted_lead_count(campaign_id)
        if current_cnt < min_buffer:
            needed = max(batch_size, min_buffer - current_cnt)
            print(f"[LeadReplenisher] Lead buffer low ({current_cnt} < {min_buffer}). Triggering replenishment of {needed} leads...")
            return await self.replenish_leads(campaign_id=campaign_id, target_count=needed)
        return {"added": 0, "status": "buffer_healthy", "total_reservoir": current_cnt}

lead_replenisher = LeadReplenisher()
