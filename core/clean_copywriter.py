import re
import random
from typing import List, Dict, Any, Optional, Tuple
from core.llm_client import llm

# Spam trigger phrases and canned corporate openings strictly forbidden in cold outreach
BANNED_PHRASES = [
    "i hope this email finds you well",
    "i wanted to reach out",
    "my name is",
    "synergy",
    "transformative",
    "cutting-edge",
    "guaranteed",
    "100% free",
    "risk-free",
    "urgent",
    "limited time offer",
    "click here",
    "act now",
    "dear sir",
    "dear madam",
    "revolutionary"
]

JARGON_PHRASES = (
    "intake log",
    "dispatch ticket",
    "intake data",
    "photo text-back",
    "photo text-backs",
    "15-sec photo text-back",
    "15-second photo text-back",
    "capture flow",
    "our system works quietly",
    "already extracted on a job",
    "i've been following your",
    "i have been following your",
    "dispatcher is the bottleneck",
    "the bottleneck for photo",
)

FAKE_TEMPLATE_OPENER_RE = re.compile(
    r"\b(?:saw|noticed)\s+.{2,45}?\s+(?:handles|offers|provides)\s+.{2,65}?\s+in\s+[A-Z][a-z]+",
    re.IGNORECASE,
)


def _extract_concrete_site_fact(
    site_signal: Optional[str],
    company_name: str,
    city: str,
    first_name: str = "",
    is_water: bool = True,
    company_intel: Optional[Dict[str, Any]] = None,
) -> str:
    """Builds a specific, grounded 1-of-1 site observation without boilerplate or robotic wording."""
    intel = company_intel if isinstance(company_intel, dict) else {}
    raw = (site_signal or "").strip()
    low = raw.lower()

    if raw and any(
        b in low
        for b in ("active 202", "active 201", "verified 90-day", "riverside st", "maple st", "storm that flooded", "since 18", "since 19")
    ):
        if any(b in low for b in ("active 202", "active 201", "verified 90-day", "riverside st", "maple st", "storm that flooded")):
            raw = ""
            low = ""

    services = [str(s).strip() for s in (intel.get("services") or []) if str(s).strip()]
    owner_note = (intel.get("ownership_note") or "").strip()
    years_note = (intel.get("years_or_founded") or "").strip()
    office_hrs = (intel.get("office_hours") or "").strip()
    intake_gap = (intel.get("intake_gap") or "").strip()

    if is_water:
        if office_hrs or any(h in low for h in ("mon-fri", "monday", "8am", "8:00", "weekday", "office hours")):
            hrs_lbl = office_hrs or "daytime office hours"
            svc_bit = f" for {services[0]}" if services else ""
            return f"Noticed your site lists {hrs_lbl}{svc_bit}, so urgent leaks after hours wait on voicemail until morning."
        if owner_note or years_note or any(k in low for k in ("family", "operating since", "locally owned", "veteran", "years in business")):
            svc_bit = f" covering {' and '.join(services[:2])}" if services else ""
            if owner_note and years_note:
                heritage = f"{owner_note} and {years_note}"
            elif owner_note:
                heritage = owner_note
            elif "years" in years_note:
                heritage = years_note
            else:
                heritage = years_note if years_note else "independently run"
            co_disp = company_name or "your shop"
            city_tail = f" around {city}" if city else ""
            variants = [
                f"Saw {co_disp} has been {heritage}{svc_bit}{city_tail} - calls still ring in fast when techs are already on jobs.",
                f"Noticed {co_disp} is {heritage}{svc_bit}{city_tail}, where repeat callers usually want answers before dialing someone else.",
                f"Running {co_disp} ({heritage}{svc_bit}{city_tail}) usually means plenty of referrals alongside busy hours when two callers hit at once.",
            ]
            return variants[(len(co_disp) + len(city or "")) % len(variants)]
        if services and (intake_gap == "form_only_intake" or "form-only" in low):
            form_variants = [
                f"Saw {company_name or 'your team'} handles {' and '.join(services[:2])} through a contact form - curious what happens when urgent callers hit voicemail after hours?",
                f"Checked {company_name or 'your'} {' and '.join(services[:2])} contact page - when two emergency callers ring while your crew is out, does voicemail ask for their photos and address?",
                f"Noticed {company_name or 'your shop'} takes {' and '.join(services[:2])} inquiries on a web form - do off-hours callers leave clear address and damage details on voicemail?",
                f"Quick question looking at your {' and '.join(services[:2])} site - how are missed after-hours calls handled before a caller tries another shop?",
            ]
            return form_variants[(len(company_name or "") + len(city or "")) % len(form_variants)]
        if services:
            return f"Saw on your site that {company_name or 'your crew'} handles {' and '.join(services[:2])}{f' in {city}' if city else ''}."
        if (intel.get("claims_247") is not False) and ("24/7" in low or "after hours" in low or "after-hours" in low or "emergency" in low):
            spec = ""
            for term in ("well pump", "repiping", "water heater", "slab leak", "sewer", "crawl space", "basement waterproofing", "mold remediation", "fire damage", "sewage", "flood", "water damage"):
                if term in low:
                    spec = term
                    break
            if spec and city:
                return f"Saw your crew handles {spec} calls in {city}."
            if "24/7" in low and intel.get("claims_247") is True:
                return f"Saw your site highlights 24/7 emergency dispatch{f' in {city}' if city else ''}, where two urgent callers ringing together still hit voicemail."
            return f"When after-hours emergency requests come in{f' around {city}' if city else ''}, missed calls often drop straight to voicemail while crews are out."
        cleaned = re.sub(r"^(?:the\s+company|we)\s+(?:provide|provides|offer|offers|operates?)\s+", "", raw, flags=re.IGNORECASE).strip().rstrip(".")
        if 10 <= len(cleaned) <= 110 and not FAKE_TEMPLATE_OPENER_RE.search(raw):
            spec_short = re.sub(rf"\b{re.escape(company_name)}\b", "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
            spec_short = re.sub(r"^(?:a\s+wide\s+range\s+of\s+|residential\s+and\s+commercial\s+)", "", spec_short, flags=re.IGNORECASE).strip()
            if 6 <= len(spec_short) <= 70:
                return f"Noticed on your site you focus on {spec_short.lower()}."
    else:
        age_sigs = [str(x).strip() for x in (intel.get("website_age_signals") or []) if str(x).strip()]
        if age_sigs and services:
            return f"Noticed {company_name or 'your site'} highlights {services[0]}, while the site {' and '.join(age_sigs[:2])}."
        if age_sigs:
            return f"Checked {company_name or 'your'} site{f' in {city}' if city else ''} and noticed it {' and '.join(age_sigs[:2])}."
        if services:
            return f"Saw on your site that {company_name or 'your team'} focuses on {' and '.join(services[:2])}{f' in {city}' if city else ''}."
        if raw and 10 <= len(raw) <= 110 and not FAKE_TEMPLATE_OPENER_RE.search(raw):
            cleaned = re.sub(r"^(?:the\s+company|we)\s+(?:provide|provides|offer|offers|operates?)\s+", "", raw, flags=re.IGNORECASE).strip().rstrip(".")
            return f"Saw on your site: {cleaned.lower()}."
    return ""

BAD_NAME_TOKENS = {
    "owner", "team", "admin", "contact", "founder", "none", "unknown", "document",
    "operated", "yemailform", "ship", "and", "service", "services", "manager",
    "dispatch", "support", "info", "sales", "office", "home", "form", "submit",
    "water", "damage", "restoration", "plumbing", "plumber", "emergency", "repair",
    "master", "heaters", "drains", "mold", "remediation",
    "is", "on", "of", "in", "at", "to", "by", "for", "with", "from", "as", "or",
    "an", "the", "before", "after", "under", "over", "into", "onto", "knew",
    "name", "title", "id", "occupied", "free", "responsible", "ordering", "this",
    "that", "these", "those", "their", "they", "we", "you", "your", "our", "my",
    "his", "her", "its", "who", "when", "where", "what", "why", "how", "will",
    "can", "may", "must", "has", "have", "had", "was", "were", "are", "been",
    "being", "do", "does", "did", "here", "there", "now", "all", "any", "some",
    "no", "not", "more", "most", "best", "top", "new", "local", "same", "about",
    "page", "site", "menu", "call", "click", "read", "learn", "next", "back",
    "privacy", "policy", "terms", "copyright", "license", "licenses", "licensing", "licensed", "insured", "bonded",
    "certified", "experienced", "qualified", "accredited", "guarantee", "warranty",
    "reviews", "review", "testimonials", "gallery", "navigation", "hiring", "career", "careers",
    "commercial", "residential", "industrial", "drainage", "plumbers", "restorations", "directory", "locations",
    "nearby", "led", "based", "built", "serving", "located", "locally", "family", "veteran", "proudly", "years",
    "sent", "thanks", "thank", "regards", "sincerely", "cheers", "fwd", "re",
    "outlook", "iphone", "android", "get", "wrote", "monday", "tuesday",
    "wednesday", "thursday", "friday", "saturday", "sunday", "mon", "tue",
    "wed", "thu", "fri", "sat", "sun",
    "needs", "need", "began", "begin", "begins", "stays", "stay", "want", "wants",
    "gets", "get", "uses", "use", "keeps", "keep", "makes", "make", "helps", "help",
    "handles", "handle", "provides", "provide", "serves", "serve", "starts", "start",
    "runs", "run", "offers", "offer", "works", "work", "looks", "look", "takes",
    "take", "goes", "comes", "every", "someone", "anyone", "nobody", "people",
    "locale", "request", "default", "homeowner", "resident", "wordpress", "elementor",
    "theme", "widget", "schema", "estimates", "quote", "quotes", "general",
    "drypro", "servpro", "puroclean", "roto", "pro", "mr", "concrete", "contractor", "glass",
    "driven", "rapid", "peak", "pure", "direct", "elite", "premier", "priority", "first",
    "apex", "summit", "allied", "american", "national", "united", "reliable", "trusted",
    "metro", "city", "county", "state", "pacific", "atlantic", "liberty", "eagle", "shield",
    "scottgray", "jesussaves", "aquavantage", "aircare", "caprock", "dryzone", "protrust", "getphound",
    "achievements", "awards", "certification", "certifications", "construction", "contractors",
    "contracting", "solutions", "properties", "company", "builders", "mitigation", "flood",
    "experts", "specialists", "group", "industries", "enterprises", "management", "engineering",
    "mechanical", "environmental", "heating", "cooling", "sewer", "septic", "roofing",
    "cleaning", "waterproofing",
    "hands", "hand", "council", "treasury", "leasing", "accounting", "billing", "claims",
    "operations", "finance", "department", "division", "emergency", "dispatching", "trust",
    "partner", "partners", "brothers", "bros", "sons", "son", "crew", "crews",
    "meet", "subscribe", "founded", "one", "two", "three", "four", "five", "six", "guido",
    "certs", "cert", "corporate", "development", "braces", "ortho", "boston", "brooklyn",
    "manhattan", "queens", "chicago", "dallas", "houston", "miami", "seattle", "denver",
    "phoenix", "portland", "toronto", "london", "sydney", "melbourne", "trump",
}


_KNOWN_2LETTER_NAMES = {"al", "bo", "ed", "jo", "ty", "cj", "dj", "jj", "jp", "jr", "kc", "pj", "tj"}

_GENERIC_SINGLE_COMPANY_WORDS = {
    "macon", "peoria", "duluth", "akron", "chicago", "austin", "dallas", "atlanta",
    "waco", "grand", "mass", "toilet", "areas", "water", "about", "home", "contact",
    "services", "service", "dry", "needs", "began", "stays", "request", "owner",
    "founder", "admin", "support", "office", "dispatch", "plumbing", "plumber",
    "plumbers", "restoration", "mold", "flood", "drain", "drains", "sewage", "repair",
}


def _safe_first_name(decision_maker: Optional[str], company_name: str = "", *, allow_owner_in_brand: bool = False) -> str:
    """Extracts a clean human first name only if it looks like a real person name."""
    raw = (decision_maker or "").strip()
    if not raw or any(ch in raw for ch in ("@", "_")) or re.search(r"\d", raw):
        return ""
    primary = re.split(r"[,;/&|]+", raw)[0].strip()
    if not primary:
        return ""
    tokens = [re.sub(r"[^a-zA-Z.]", "", t) for t in primary.split() if t]
    if not tokens:
        return ""
    if tokens[0].lower() in ("dr.", "doctor") and len(tokens) >= 2:
        cand = tokens[1]
        if cand.isalpha() and 2 <= len(cand) <= 16 and cand.lower() not in BAD_NAME_TOKENS:
            return f"Dr. {cand.capitalize()}"
    if tokens[0].lower() == "meet" and len(tokens) >= 2:
        tokens = tokens[1:]
    first = tokens[0]
    if not first.isalpha() or not (2 <= len(first) <= 13):
        return ""
    if re.search(r"[a-z][A-Z]", first) or any(tok.isupper() for tok in tokens if len(tok) > 2):
        return ""
    f_low = first.lower()
    if len(first) == 2 and f_low not in _KNOWN_2LETTER_NAMES:
        return ""
    if any(tok.lower() in BAD_NAME_TOKENS for tok in tokens):
        return ""
    if any(
        sub in f_low
        for sub in ("form", "ship", "funding", "info", "modal", "wrapper", "btn", "widget", "admin", "support", "dispatch", "service", "staff", "guest", "noreply", "webmaster", "office", "desk", "ghcsr", "licen")
    ):
        return ""
    if not re.search(r"[aeiouy]", f_low):
        return ""
    co_compact = re.sub(r"[^a-z]", "", (company_name or "").lower())
    if (not allow_owner_in_brand) and co_compact and len(f_low) >= 4 and (f_low == co_compact[:len(f_low)] or f_low in co_compact):
        return ""
    if any(t.lower() in ("yemailform", "document", "operated", "ship", "shipfundinginfo") for t in tokens):
        return ""
    if len(tokens) >= 2 and any(
        t.lower() in {
            "construction", "restoration", "plumbing", "services", "service", "company",
            "solutions", "properties", "contracting", "contractors", "builders", "mitigation",
            "remediation", "cleaning", "group", "llc", "inc", "corp",
        }
        for t in tokens[1:]
    ):
        return ""
    return first.capitalize()


def _normalize_company_label(company_name: str) -> str:
    import html as _html
    clean = _html.unescape(company_name or "").strip(" \t\r\n|-,/")
    clean = re.sub(r"^[›»•|\-–—\s]+", "", clean)
    clean = re.sub(r"\s*/\s*(?:ESP|Main|ENG|EN)\b", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\((?:Main|24/7)\)\s*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r",?\s*\b(?:LLC|L\.L\.C\.|Inc\.?|Corp\.?|Co\.?|Ltd\.?)\s*\.?$", "", clean, flags=re.IGNORECASE).strip(" ,.-/")
    clean = re.sub(r"\bAndgeneralcontracting\b", "& General Contracting", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndgas\b", "& Gas", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndheating\b", "& Heating", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndcooling\b", "& Cooling", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAndmechanical\b", "& Mechanical", clean, flags=re.IGNORECASE)
    clean = re.sub(r"\bAnddrain\b", "& Drain", clean, flags=re.IGNORECASE)
    return clean


def is_valid_company_brand(company_name: str) -> bool:
    """Returns True only when company_name reads like a genuine business brand safe for greetings."""
    clean = _normalize_company_label(company_name)
    if not clean or not (4 <= len(clean) <= 34) or "@" in clean or "/" in clean:
        return False
    if not clean[0].isalnum():
        return False
    if " " not in clean and (clean[0].isdigit() or clean[0].islower()):
        return False
    low = clean.lower()
    if " " not in clean and low in _GENERIC_SINGLE_COMPANY_WORDS:
        return False
    bad_company = any(
        b in low
        for b in (
            "contact ", "24 hour", "24/7", "emergency mitigation", "home",
            "about us", "about ", "same", "water damage", "service team", "your team",
            "drains &", "water heaters", "orlando plumber", "atlanta plumber",
            "professional mold", "residential plumbing", "plumber in ", "plumbers in ",
            "sewage", "crawl space", "flooded basement", "basement waterproofing",
            "mold removal", "mold remediation", "flood management", "restoration contractor",
            "restoration company", "restoration service", "emergency restoration",
            "property damage", "free local", "#1 ", "iicrc", "global locator",
            "locator", "free ", "comprehensive ", "storm damage", "flood &",
            "flood and", "mitigation &", "emergency plumber", "waterproofing consultant",
            "drainage and", "mold inspection", "sewage backup",
            "restoration in ", "plumbing in ", " office", "request an",
            "concrete contractor", "water, fire", "disaster restoration",
            "plumbers of ", "plumber of ", "restoration of ",
        )
    ) or bool(re.search(r"\bin\s+[a-z\s]+(?:,\s*[a-z]{2}|\s+[a-z]{2})$", low)) or bool(
        re.match(r"^(?:plumber|plumbers|plumbing|water damage|restoration|mold)\b.*\s(?:[A-Za-z]{2}|#\d+)$", clean, re.IGNORECASE)
    ) or low in ("request an", "pro", "clean", "service", "restore")
    is_domain_like = any(tld in low for tld in (".com", ".net", ".org", ".io", ".co", ".us"))
    is_city_state = bool(re.match(r"^[a-z .'-]+,\s*[a-z]{2}$", low))
    is_unspaced_slug = len(clean) >= 13 and " " not in clean and (
        len(clean) >= 17 or any(
            k in low
            for k in (
                "water", "flood", "mold", "restoration", "damage", "cleanup", "frenchdrain",
                "plumbing", "heating", "rooter", "drain", "sewer", "septic", "restore",
                "boilers", "service", "team",
            )
        )
    )
    return not (bad_company or is_domain_like or is_city_state or is_unspaced_slug)


def _safe_company_greeting(company_name: str, first_name: str = "") -> str:
    if first_name:
        return f"Hi {first_name},"
    clean = _normalize_company_label(company_name)
    if is_valid_company_brand(clean):
        return f"Hey {clean} team,"
    return "Hi there,"


def spin_text(text: str) -> str:
    """
    Evaluates nested or simple spintax {option1|option2|option3} to produce unique variations
    for every lead, preventing cross-inbox ESP fingerprinting across your 20 accounts.
    """
    pattern = re.compile(r'\{([^{}]+)\}')
    while True:
        match = pattern.search(text)
        if not match:
            break
        options = match.group(1).split('|')
        text = text[:match.start()] + random.choice(options) + text[match.end():]
    return text

def sanitize_subject(raw_subject: str, company_name: str, city: str = "", preserve_case: bool = False) -> str:
    """Enforces clean subject line containing their town when known (or preserved proper case when explicitly enabled)."""
    raw = (raw_subject or "").strip()
    if preserve_case and raw:
        clean_p = re.sub(r'["\'!?:;]', '', raw)
        clean_p = re.sub(r'\s+', ' ', clean_p).strip()
        if len(clean_p) > 58:
            clean_p = clean_p[:58].rsplit(' ', 1)[0].strip()
        return clean_p
    clean = raw.lower()
    clean = re.sub(r'["\'!?:;]', '', clean)
    clean = re.sub(r'\s+', ' ', clean)

    # Strip canned cold cliches
    clean = re.sub(r'\b(quick question|partnership opportunity|quick inquiry|introduction)\b', '', clean).strip()
    clean = re.sub(r'\s+', ' ', clean)

    raw_town = (city or "").split(",")[0].strip().lower()
    raw_town = re.sub(r'["\'!?:;.,]', '', raw_town)
    skip_towns = {"", "local", "remote", "usa", "us", "united states", "nationwide", "global", "unknown", "none", "n/a", "remote / local"}
    town = raw_town if (raw_town not in skip_towns and 3 <= len(raw_town) <= 22) else ""

    if len(clean) > 40:
        clean = clean[:40].rsplit(' ', 1)[0].strip()

    # If empty or 1 short word, build a crisp 2-3 word internal subject without alarmist spam triggers
    if len(clean) < 5 or len(clean.split()) < 2:
        co_words = [w for w in re.sub(r'[,.;:!&]+', ' ', (company_name or "").lower()).split() if w not in ("llc", "inc", "corp", "co", "ltd")]
        co_pick = co_words[:3] if (len(co_words) >= 3 and co_words[1] in ("in", "of", "and", "&") and len(" ".join(co_words[:3])) <= 18) else co_words[:2]
        while len(co_pick) > 1 and co_pick[-1] in ("in", "of", "and", "&", "for"):
            co_pick.pop()
        co_tag = " ".join(co_pick) if co_pick else (town or "calls")
        if len(co_tag) > 20 and co_words:
            co_tag = co_words[0]
        clean = f"{co_tag} after hours".strip()
        if len(clean) > 38:
            clean = clean[:38].rsplit(' ', 1)[0].strip()

    if town and town not in clean:
        base_words = [w for w in clean.split() if w]
        cand = f"{clean} {town}".strip() if len(clean) <= 22 else f"{' '.join(base_words[:2])} {town}".strip()
        if len(cand) > 42:
            cand = f"quick q - {town}" if len(town) <= 20 else town[:40]
        clean = cand

    return clean.lower().strip()


def _strip_leading_greeting(text: str) -> str:
    """Strips an entire leading greeting (including comma company names) safely."""
    raw = (text or "").strip()
    if not raw:
        return ""
    first_line, _sep, rest = raw.partition("\n")
    if re.match(r"^(?:Hi|Hey|Hello|Dear)\b[^\n]*,\s*$", first_line.strip(), re.IGNORECASE):
        return rest.strip()
    m_inline = re.match(
        r"^(?:Hi|Hey|Hello|Dear)\b[^\n]{1,70}?(?:(?:team|there|folks)\s*,|,)\s*(.*)",
        raw,
        re.IGNORECASE | re.DOTALL,
    )
    return m_inline.group(1).strip() if m_inline else raw


def sanitize_body(
    body: str,
    max_words: int = 120,
    append_signature: bool = True,
    sender_name: str = "Ansh",
    max_words_cap: int = 130,
) -> str:
    """Strips URLs, markdown links, banned cliches, normalizes dashes/paragraphs, and preserves clean sender signature."""
    max_words = min(max_words, max(130, int(max_words_cap or 130)))
    text = spin_text((body or "").strip())
    text = text.replace("\u2014", " - ").replace("\u2013", "-").replace("\u2011", "-")

    # Enforce plain text & zero links (strip HTML tags, markdown links, raw URLs, mailto, domain/path links)
    text = re.sub(r'<img\b[^>]*>', '', text, flags=re.IGNORECASE)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</?(?:p|div|span|b|strong|i|em|u|a|html|body|table|tr|td)\b[^>]*>', '', text, flags=re.IGNORECASE)
    import html as _html
    text = _html.unescape(text)
    text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
    text = re.sub(r'mailto:\S+', '', text, flags=re.IGNORECASE)
    text = re.sub(r'https?://\S+', '', text, flags=re.IGNORECASE)
    text = re.sub(r'www\.\S+', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\b[a-z0-9\-]+\.(?:com|net|org|io|co|us|ai|app)/\S+', '', text, flags=re.IGNORECASE)

    text = re.sub(r'(?i)\bmy name is\s+([A-Z][a-z]+)\b', r"I'm \1", text)
    for phrase in BANNED_PHRASES:
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        text = pattern.sub('', text)

    # Strip hallucinated form/page claims (e.g. "8 fields", "3 subpages", "12 steps")
    text = re.sub(r'\b\d+\s+(fields|sub-?pages|screens)\b', 'the current intake', text, flags=re.IGNORECASE)
    text = re.sub(r'\ban\s+(caller|call|homeowner|missed|shop|crew|team)\b', r'a \1', text, flags=re.IGNORECASE)

    eff_sender = (sender_name or "Ansh").strip() or "Ansh"
    esc_sender = re.escape(eff_sender)
    # Strip broken placeholders / stiff corporate closers / stray 'Aaron', keeping real sender signature intact
    text = re.sub(r'(?im)\n*\[\s*(?:your|sender|my)?\s*name\s*\]\s*$', '', text).strip()
    text = re.sub(
        rf'(?i)\n*(warm\s+regards|best\s+regards|kind\s+regards|sincerely)[\s,.:]*(-?\s*(?:{esc_sender}|ansh|aaron|\[[^\]]+\])|\s*growth\s*partner|\s*team)?\s*$',
        '',
        text,
    ).strip()
    text = re.sub(r'(?i)\n*(?:-\s*)?aaron\s*$', '', text).strip()
    text = re.sub(r'(?im)\n*(?:-\s*)?growth\s+partner\s*$', '', text).strip()

    # Clean malformed plural possessives, inline jargon, and accidental capital after comma splice
    text = re.sub(r"\bplain[- ]text\s+(?:walk[- ]?through|example|demo)\b", "quick walkthrough", text, flags=re.IGNORECASE)
    text = re.sub(r"([A-Za-z]+s)['’]s\b", r"\1'", text)
    text = re.sub(r",[ \t]+(Our|We|When|Rather|Whenever|Instead)\b", lambda m: ", " + m.group(1).lower(), text)

    # Move inline "...useful. - <Sender>" onto its own clean signature paragraph
    text = re.sub(rf"[ \t]+(-\s*(?:{esc_sender}|Ansh))\s*$", r"\n\n\1", text)

    text = re.sub(r'\s*,\s*\.', '.', text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    lines_clean = text.splitlines()
    if len(lines_clean) >= 3 and re.match(r"^(?:Hi|Hey|Hello|Dear)\b", lines_clean[0].strip(), re.IGNORECASE):
        i_echo = 1
        while i_echo < len(lines_clean) and not lines_clean[i_echo].strip():
            i_echo += 1
        if (
            i_echo < len(lines_clean)
            and re.match(r"^[A-Za-z0-9&',.\-\s]{1,45}\bteam,$", lines_clean[i_echo].strip(), re.IGNORECASE)
            and lines_clean[i_echo].strip().lower() in lines_clean[0].lower()
        ):
            lines_clean.pop(i_echo)
            text = re.sub(r'\n{3,}', '\n\n', "\n".join(lines_clean)).strip()

    # Preserve paragraph breaks if trimming to word cap (never flatten newlines via split/join!)
    limit_w = (max_words - 4) if append_signature else max_words
    if len(text.split()) > limit_w:
        paras = [p.strip() for p in text.split("\n\n") if p.strip()]
        kept_paras = []
        used_words = 0
        for p in paras:
            pw = p.split()
            if used_words + len(pw) <= limit_w:
                kept_paras.append(p)
                used_words += len(pw)
            else:
                rem = max(0, limit_w - used_words)
                if rem >= 6:
                    partial = " ".join(pw[:rem])
                    last_end = max(partial.rfind('.'), partial.rfind('?'))
                    if last_end > len(partial) // 2:
                        kept_paras.append(partial[:last_end + 1])
                break
        if kept_paras:
            text = "\n\n".join(kept_paras).strip()
        else:
            partial = " ".join(text.split()[:limit_w])
            last_end = max(partial.rfind('.'), partial.rfind('?'))
            text = partial[:last_end + 1] if last_end > len(partial) // 2 else partial

    if append_signature and text:
        tail = "\n".join(text.splitlines()[-2:]).lower()
        sender_key = eff_sender.split()[0].lower()
        if eff_sender.lower() not in tail and sender_key not in tail and "ansh" not in tail:
            sig_choice = random.choice((f"- {eff_sender}", f"Thanks,\n{eff_sender}", f"Best,\n{eff_sender}"))
            text = f"{text.rstrip()}\n\n{sig_choice}"

    return text

# In-memory cache for dynamic LLM industry intelligence (analyzed on the fly, zero hardcoding)
_DYNAMIC_INDUSTRY_CACHE: Dict[str, Dict[str, str]] = {}

async def resolve_industry_intelligence(icp_text: Optional[str], company_name: str, offer: str) -> Dict[str, str]:
    """
    Dynamically analyzes ANY industry on earth using Groq 120B on the fly:
    - Zero hardcoded industry dictionaries or keyword regex limits.
    - Caches analyzed profiles in memory for ultra-fast performance across lead batches.
    - Extracts authentic customer nouns, natural friction, and local peer benchmarks.
    """
    cache_key = (icp_text or company_name or "local business").strip().lower()
    if cache_key in _DYNAMIC_INDUSTRY_CACHE:
        return _DYNAMIC_INDUSTRY_CACHE[cache_key]

    prompt = f"""
Analyze this business niche to extract authentic, native vocabulary for a high-converting, non-salesy B2B cold email:
- Target Company / ICP: {icp_text or 'Local Business'} ({company_name})
- Our Agency Offer: {offer}

Return a valid JSON object with these EXACT keys:
- "industry_name": short clean name of their industry (e.g. "luxury yacht charter", "commercial roofing", "pediatric dental")
- "client_term": exact noun they use for their paying customers (e.g. "charter guests", "homeowners", "patients", "drivers", "buyers", "members")
- "friction_element": the typical mobile drop-off bottleneck (e.g. "intake form", "photo quote request", "booking calendar")
- "solution_desc": what a 1-tap mobile fix does (e.g. "book consults directly", "request instant photo estimates", "check charter availability")
- "peer_benchmark": an authentic 1-sentence local peer observation (e.g. "Most top contractors in your area now offer instant 1-tap mobile estimates")
- "asset_name": low-friction peer question or direct workflow answer (e.g. "explaining how overflow texts trigger", "sharing how crews wire missed-call alerts")
"""
    system_prompt = "You are an elite B2B sales intelligence analyst. Extract authentic native niche vocabulary without marketing buzzwords. Return valid JSON."
    
    try:
        profile = await llm.generate_json(prompt, system_prompt)
        if not profile or not profile.get("client_term"):
            raise ValueError("Sparse LLM profile")
    except Exception:
        profile = {
            "industry_name": icp_text or "local business",
            "client_term": "visitors",
            "friction_element": "intake form",
            "solution_desc": "schedule directly without waiting for a callback",
            "peer_benchmark": "Most top teams in your area have shifted to instant mobile self-scheduling to capture after-hours interest",
            "asset_name": "how overflow texts capture callers before they hang up"
        }

    _DYNAMIC_INDUSTRY_CACHE[cache_key] = profile
    return profile

async def generate_safe_sequence(
    company_name: str,
    website: str,
    offer: str,
    detected_pain: str,
    decision_maker: Optional[str] = None,
    icp: Optional[str] = None,
    angle: str = "friction",
    extra_context: Optional[Dict[str, Any]] = None,
    strategy_json: Any = None,
    location: str = "",
    campaign_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Generates a plain-text cold email sequence:
    1 initial email + 4 follow-ups (`max_cold_touches=5`) for B2B/restoration, or 3 for job_search.
    """
    from core.campaign_profile import resolve_campaign_profile
    from core.campaign_media import extract_campaign_rules
    profile = resolve_campaign_profile(
        campaign_id=campaign_id,
        icp=icp or "",
        offer=offer or "",
        location=location or "",
        strategy_json=strategy_json,
    )
    rules_seq = extract_campaign_rules(strategy_json)
    custom_rule_parts = []
    if rules_seq.get("why_now_hook"):
        custom_rule_parts.append(f"Why reaching out: {rules_seq['why_now_hook']}")
    if rules_seq.get("proof_of_work"):
        custom_rule_parts.append(f"Proof of work (include concisely, zero hype): {rules_seq['proof_of_work']}")
    if rules_seq.get("custom_copy_rules"):
        custom_rule_parts.append(rules_seq["custom_copy_rules"])
    custom_rule_line = f"\n- CAMPAIGN-SPECIFIC RULES: {' | '.join(custom_rule_parts)}" if custom_rule_parts else ""
    sender_name = profile["sender_name"]
    clean_domain = website.replace("https://", "").replace("http://", "").replace("www.", "").split("/")[0]
    city_only = (location or "").split(",")[0].strip()

    first_name = _safe_first_name(decision_maker, company_name=company_name)
    salutation = _safe_company_greeting(company_name, first_name)

    if profile["is_job_search"] or profile["is_general_b2b"] or profile.get("is_self_serve_saas"):
        role_desc = (
            "engineering candidate / builder reaching out about internships or full-time roles"
            if profile["is_job_search"]
            else f"outbound B2B specialist offering: {profile['offer']}"
        )
        mode_rules = (
            "Write sincere, concise candidate outreach from a real developer/builder (zero agency pricing, zero missed-call pitches). Highlight real product/stack fit and concrete work."
            if profile["is_job_search"]
            else f"Focus strictly on this exact B2B offer: {profile['offer']} for ICP: {profile['icp']}. NEVER mention missed calls, homeowners, damage photos, or restoration workflows unless the offer explicitly says so. Answer their biggest onboarding/disruption fear first, mention we only work with one company per area, zero links in email #1, end with one easy question."
        )
        max_s = profile["max_cold_touches"]
        prompt = f"""
Write a crisp, high-reply {max_s}-touch plain-text email sequence (Touch 1 + {max_s - 1} follow-ups) for:
- Target Company: {company_name} (Domain: {clean_domain})
- Target City / Town: {city_only or "local"}
- Target Audience / ICP: {profile['icp']}
- Salutation to start Touch 1 with: "{salutation}"
- Verified Detail / Context: {detected_pain or "Relevant growth/engineering focus"}
- Sender Identity: {sender_name} ({role_desc})
- Core Pitch / Background: {profile['offer']}

RULES:
- {mode_rules}{custom_rule_line}
- Touch 1: 50 to 90 words, 0 links, plain text only, open with ONE real fact about them, answer their biggest fear first, mention 1 company per area (for B2B), end with ONE easy question, signed "- {sender_name}".
- Follow-ups (2-{max_s}): threaded 25 to 60 words each (final touch is a polite closing note), zero links, zero hype ("just bumping this", "synergy", "guaranteed"), signed "- {sender_name}".
- Subject: 2-5 lowercase words including their town ({city_only.lower() or "local"}) when known, no punctuation.
Return ONLY valid JSON with keys: "subject", "step_1", "step_2", "step_3", "step_4"{', "step_5"' if max_s >= 5 else ''}.
"""
        result = await llm.generate_json(prompt, f"You write natural, concise, personalized {profile['mode']} emails signed by {sender_name}.")
        if not isinstance(result, dict):
            result = {}
        raw_subj = str(result.get("subject") or f"{company_name[:16].lower()} {city_only.lower()}".strip())
        subject = sanitize_subject(raw_subj, company_name, city=city_only)
        offer_short = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", profile["offer"]).strip()[:130]
        if profile["is_job_search"]:
            fallbacks = {
                1: f"{salutation}\n\nI've been following what {company_name} is building and wanted to reach out directly. {offer_short}.\n\nAre you open to a quick look at my work or an internship/engineering chat?\n\n- {sender_name}",
                2: f"{salutation}\n\nWanted to follow up briefly in case this got buried - happy to send over a short portfolio note showing relevant systems I've built.\n\nWorth sending that over?\n\n- {sender_name}",
                3: f"{salutation}\n\nRespect how busy the team is at {company_name}, so I won't crowd your inbox further. Feel free to reply anytime if there's an opening or project I can contribute to.\n\n- {sender_name}",
                4: f"{salutation}\n\nWon't keep crowding your inbox at {company_name} - feel free to reply anytime if hiring opens up.\n\n- {sender_name}",
                5: f"{salutation}\n\nWon't keep crowding your inbox at {company_name} - feel free to reply anytime if hiring opens up.\n\n- {sender_name}",
            }
        else:
            area_label = city_only or "your area"
            fallbacks = {
                1: f"{salutation}\n\nNoticed {company_name}'s focus around {profile['icp']} in {area_label}. {offer_short} runs alongside your existing tools so your team has zero workflow disruption, and we only work with one company per area.\n\nOpen to seeing a quick example, or already covered cleanly right now?\n\n- {sender_name}",
                2: f"{salutation}\n\nQuick follow-up - there is nothing to migrate or disrupt for your staff, and I'm happy to send a brief example tailored to {company_name}.\n\nWant me to share that?\n\n- {sender_name}",
                3: f"{salutation}\n\nChecking back once on {offer_short.lower()} for {company_name} - since we keep markets exclusive to one team per area around {area_label}, wanted to check your priority.\n\nWorth exploring, or hold off this quarter?\n\n- {sender_name}",
                4: f"{salutation}\n\nChecking once more before locking in {area_label} since we only partner with one company per market - open to a quick look for {company_name}?\n\n- {sender_name}",
                5: f"{salutation}\n\nWon't keep crowding your inbox at {company_name} - feel free to reply anytime if this moves up your list later.\n\n- {sender_name}",
            }
        steps = {"subject": subject}
        for s in range(1, max_s + 1):
            key = f"step_{s}"
            raw_content = str(result.get(key) or result.get(f"day_{s}") or "").strip()
            if not raw_content or len(raw_content.split()) < 8 or "water damage" in raw_content.lower() or "homeowner" in raw_content.lower():
                raw_content = fallbacks[s]
            clean_text = sanitize_body(raw_content, max_words=100, sender_name=sender_name)
            steps[key] = clean_text
            steps[f"day_{s}"] = clean_text
        return steps

    # Dynamic LLM Industry Intelligence for local/restoration B2B
    ind_profile = await resolve_industry_intelligence(icp, company_name, offer)
    ind_key = ind_profile.get("industry_name", "local business")
    client_noun = ind_profile.get("client_term", "visitors")
    friction_noun = ind_profile.get("friction_element", "intake form")
    peer_benchmark_text = ind_profile.get("peer_benchmark", "Most top teams in your area have shifted to instant mobile self-scheduling")
    asset_name_text = ind_profile.get("asset_name", "the 1-tap mobile mockup")
    solution_desc_text = ind_profile.get("solution_desc", "schedule directly without waiting for a callback")

    # Parse decision maker name safely (never use HTML tokens or generic words as names)
    first_name = _safe_first_name(decision_maker, company_name=company_name)
    has_name = bool(first_name)
    salutation = _safe_company_greeting(company_name, first_name)

    # Assess whether we have deep verified data or sparse data
    has_deep_data = bool(
        detected_pain and 
        len(detected_pain.strip()) > 5 and 
        not any(generic in detected_pain.lower() for generic in ["friction in mobile client intake", "general", "n/a", "unknown"])
    )

    angle_instructions = {
        "friction": f"Focus primarily on the exact UX drop-off, form latency, and mobile friction where {client_noun} abandon.",
        "revenue": f"Focus on the estimated financial leak and lost inquiries/consults caused by the friction.",
        "benchmark": f"Focus on peer comparison: {peer_benchmark_text}."
    }.get(angle, f"Focus on the specific friction discovered during site crawl.")

    # Fetch live heuristics from Second Brain scoped cleanly to campaign_id & mode
    from core.feedback_loop import second_brain
    second_brain_directives = second_brain.get_second_brain_heuristics(
        campaign_id=profile.get("campaign_id"),
        mode=profile.get("mode"),
    )

    prompt = f"""
You are the world's elite B2B cold outreach copywriter (25%+ reply rate, 0% spam score).

Write an ideal 5-touch plain-text email sequence (1 initial email + 4 follow-ups) tailored specifically for the {ind_key.upper()} industry:
- Target Company: {company_name} (Domain: {clean_domain}, Town: {city_only or 'local'})
- Target Industry: {ind_key.title()} (Audience: {client_noun})
- Salutation: "{salutation}"
- Specific Friction Discovered: {detected_pain if has_deep_data else f'Mobile {friction_noun} friction'}
- Industry Native Solution: {solution_desc_text}
- Industry Peer Benchmark: {peer_benchmark_text}
- Our Agency Offer: {offer}
- Target ICP: {icp or ind_key}
- Strategic Copy Angle: {angle_instructions}{custom_rule_line}
{f"- SECOND BRAIN OPTIMIZATION DIRECTIVES:\n{second_brain_directives}" if second_brain_directives else ""}

WORD COUNT & OUTCOME COPY RULES:
1. Plain text ONLY, ZERO links anywhere in Touch 1 (and follow-ups), ZERO spam words, speak in everyday business English.
2. Touch 1 structure:
   - Open with ONE real fact about {company_name} (from discovered site context).
   - Answer their biggest fear FIRST upfront (nothing changes with their phone number, crew apps, or dispatcher).
   - State calmly that we only work with ONE company per service area ({city_only or 'their area'}).
   - End with ONE easy low-pressure question, signed "- {sender_name}" (65 to 100 words).
3. Follow-ups (2 to 5): 25 to 60 words each (Touch 5 Day 15 is a polite final note), keep market exclusivity clear, zero links, end touches 2-4 with 1 easy question.
4. STRICT PROHIBITIONS: ZERO lecturing, ZERO fake storm/case-study claims, ZERO clichés ('synergy', 'guaranteed', 'closing this file'), ZERO dollar figures.

TOUCH REQUIREMENTS:
- "subject": 2-4 strictly lowercase words INCLUDING their town ({city_only.lower() or 'local'}), no punctuation.
- "step_1" (Day 1), "step_2" (Day 3), "step_3" (Day 7), "step_4" (Day 11), "step_5" (Day 15 closing note).

Return a valid JSON object with keys:
"subject", "step_1", "step_2", "step_3", "step_4", "step_5"
"""

    system_prompt = f"You write genuine, persuasive plain-text emails for {ind_key} owners with real-fact openers, fear removal first, area exclusivity, and zero spam triggers."

    result = await llm.generate_json(prompt, system_prompt)
    if not isinstance(result, dict):
        result = {}

    # 1. Lowercase subject line with their town
    raw_subj = str(result.get("subject") or f"quick q {city_only or company_name}")
    subject = sanitize_subject(raw_subj, company_name, city=city_only)

    # 2. Direct Commercial Fallbacks
    concrete_open = _extract_concrete_site_fact(detected_pain, company_name, city_only, first_name=first_name, is_water=True)
    open_prefix = f"{concrete_open} " if concrete_open else f"Checked out {company_name}'s site{f' in {city_only}' if city_only else ''}. "
    area_nm = city_only or "your area"
    touch1_body = (
        f"{salutation}\n\n"
        f"{open_prefix}Nothing changes with your phone number or crew routine, and your techs install zero new apps - this only steps in behind your current line when a call goes unanswered to grab the homeowner's address and damage photo.\n\n"
        f"We only work with one restoration company per area around {area_nm}. Open to a quick look, or all set with calls right now?"
    )

    fallbacks = {
        1: touch1_body,
        2: f"{salutation}\n\nQuick follow-up - there are no new numbers to learn or software to swap for {company_name}, yet missed callers text back their street address and damage photos straight to dispatch.\n\nWant to see how that looks for {company_name}?",
        3: f"{salutation}\n\nWanted to clarify - callers still dial {company_name}'s exact phone number, and because we only partner with one shop in {area_nm}, we keep your territory exclusive.\n\nOpen to running a quick phone test?",
        4: f"{salutation}\n\nChecking once more before locking in {area_nm} since we only take on one company per area - is catching missed emergency calls on the radar for {company_name}?",
        5: f"{salutation}\n\nWon't keep crowding your inbox for {company_name}. If after-hours call coverage ever moves up your list later, feel free to reply anytime.",
    }

    steps = {"subject": subject}
    for s in range(1, profile["max_cold_touches"] + 1):
        key = f"step_{s}"
        alt_key = f"day_{s}"
        raw_content = result.get(key) or result.get(alt_key) or ""
        raw_content = raw_content.strip()

        if not raw_content or len(raw_content.split()) < 5:
            raw_content = fallbacks[s]

        # In Touch 1, normalize salutation completely (including comma company names like "ARP Plumbing, Drains, Sewer")
        if s == 1 and raw_content:
            stripped = _strip_leading_greeting(raw_content)
            if stripped != raw_content.strip():
                raw_content = f"{salutation}\n\n{stripped}"
            elif not raw_content.startswith(salutation):
                raw_content = f"{salutation}\n\n{raw_content}"

        # Allow genuine, well-crafted emails up to 100 words across touches
        clean_text = sanitize_body(raw_content, max_words=100, sender_name=sender_name)
        steps[key] = clean_text
        # Backward compatibility alias
        steps[f"day_{s}"] = clean_text

    return steps


def _is_valid_ny27_copy(subject: str, body: str, first_name: str = "") -> bool:
    """Validate that New Year 2027 outreach contains every personalized requirement."""
    s_low = (subject or "").lower()
    b_low = (body or "").lower()
    if "happy new year" not in s_low or "happy new year" not in b_low:
        return False
    if first_name and len(first_name) >= 2 and first_name.lower() not in s_low:
        return False
    if not ("computer science" in b_low or "engineering student" in b_low):
        return False
    if not ("ai consultant" in b_low or "ai consulting" in b_low or "custom" in b_low):
        return False
    if not ("family" in b_low or "freedom" in b_low):
        return False
    if not ("first 5" in b_low or "first five" in b_low or "no cost" in b_low):
        return False
    return len(body.split()) >= 85


async def generate_dynamic_touch1(
    company_name: str,
    city: str,
    decision_maker: Optional[str] = None,
    lead_idx: int = 0,
    offer: Optional[str] = None,
    icp: Optional[str] = None,
    pitch_angle: Optional[str] = None,
    campaign_mode: Optional[str] = None,
    strategy_json: Any = None,
    company_intel: Optional[Dict[str, Any]] = None,
    skip_llm: bool = False,
) -> Dict[str, str]:
    """
    Adaptive Touch 1 generator used by lead replenishment & reroutes:
    Routes cleanly across `missed_call_restoration`, `general_b2b`, and `job_search`
    with zero cross-campaign copy bleed.
    """
    from core.feedback_loop import second_brain
    from core.campaign_profile import resolve_campaign_profile
    from core.campaign_media import extract_campaign_rules

    clean_company = _normalize_company_label(company_name) or "your team"
    safe_first = _safe_first_name(decision_maker, company_name=clean_company)
    greeting = _safe_company_greeting(clean_company, safe_first)
    has_real_brand = _safe_company_greeting(clean_company, "") != "Hi there,"
    prompt_company = clean_company if has_real_brand else "your team"

    eff_strat = strategy_json
    if campaign_mode and not eff_strat:
        eff_strat = {"campaign_mode": campaign_mode}
    profile = resolve_campaign_profile(icp=icp or "", offer=offer or "", location=city or "", strategy_json=eff_strat)
    rules_t1 = extract_campaign_rules(eff_strat)
    t1_rule_parts = []
    if rules_t1.get("why_now_hook"):
        t1_rule_parts.append(f"Why reaching out: {rules_t1['why_now_hook']}")
    if rules_t1.get("proof_of_work"):
        t1_rule_parts.append(f"Proof of work to cite cleanly: {rules_t1['proof_of_work']}")
    if rules_t1.get("custom_copy_rules"):
        t1_rule_parts.append(rules_t1["custom_copy_rules"])
    custom_rule_t1 = f"- CAMPAIGN-SPECIFIC RULES (MUST FOLLOW): {' | '.join(t1_rule_parts)}\n" if t1_rule_parts else ""
    is_water = profile["is_restoration"]
    is_job = profile["is_job_search"]
    is_ny27 = bool(profile.get("new_year_2027"))
    if is_ny27:
        safe_first = _safe_first_name(decision_maker, company_name=clean_company, allow_owner_in_brand=True)
        greeting = _safe_company_greeting(clean_company, safe_first)
        if clean_company and clean_company.lower() not in ("your team", "unknown", "owner", "home", "contact"):
            has_real_brand = True
            prompt_company = clean_company[:55].strip()
    max_w = int(profile.get("max_body_words") or 120)
    preserve_subj_case = bool(profile.get("preserve_subject_case"))
    sender_name = profile["sender_name"]
    heuristics = second_brain.get_second_brain_heuristics() if is_water else ""

    # Load distilled principles from knowledge_base/ playbooks
    kb_principles = ""
    if not is_job:
        try:
            from pathlib import Path as _Path
            kb_dir = _Path(__file__).resolve().parent.parent / "knowledge_base"
            parts_kb = []
            for fname in ("yc_startup_school_first_customers.md", "aaron_shepherd_demand_mining_playbook.md"):
                fp = kb_dir / fname
                if fp.exists():
                    parts_kb.append(fp.read_text(encoding="utf-8", errors="ignore")[:650])
            kb_principles = "\n".join(parts_kb)
        except Exception:
            pass

    if is_water:
        named_hypotheses = [
            ("live_preview_page", f"human 3-short-paragraph note to {prompt_company} in {city}: open with a grounded observation about after-hours calls hitting voicemail while crews are out; explain honestly you built a working phone preview tailored for {prompt_company} where missed callers automatically get a text from their existing line for street address + damage photos; ask if they want the sample preview link to try on their phone"),
            ("missed_call_question", f"curiosity-led peer note to {prompt_company} in {city}: ask how they currently lock in street addresses and leak photos when callers ring after hours while techs are already tied up on jobs; explain briefly how an automated text behind their existing company number grabs both without crew apps; ask an easy binary question whether every call is answered 24/7 live or worth seeing how it runs"),
            ("value_stack_offer", f"direct 3-box value note to {prompt_company} in {city}: ask plainly if automating missed-call texts behind their existing phone line to capture homeowner address + 1-2 water damage photos to the on-call cell - with zero number changes or tech apps - would be worth a quick 60-second look"),
            ("blind_dispatch_pain", f"dispatch clarity note to {prompt_company} in {city}: highlight how voicemails rarely give dispatchers the street address or photo severity needed before dispatching; explain how an automated text from their existing line captures both upfront before homeowners call someone else; ask if they are open to a quick test or already covered live 24/7"),
        ]
    elif is_job:
        named_hypotheses = [
            ("builder_proof", f"sincere 2-3 sentence engineering/internship note to {prompt_company}: tie directly to their product/team signal if present, explain concisely in 1 grounded sentence what {sender_name} builds ({offer or profile['offer']}), and ask respectfully if the team has room for an intern/contributor or is open to a quick look at my work"),
            ("team_fit_question", f"concise peer note to {prompt_company}: mention why {prompt_company} caught your attention, share core hands-on background ({offer or profile['offer']}) cleanly with zero agency hype, and ask who handles engineering/role chats or if you can share your portfolio"),
        ]
    else:
        named_hypotheses = [
            ("offer_mechanism", f"clear 2-sentence B2B note to {prompt_company} in {city}: explain concisely how {offer or profile['offer']} helps teams like {profile['icp']}, using site context if relevant, and close with one calm binary question"),
            ("pain_question", f"concise peer observation to {prompt_company} in {city} regarding {offer or profile['offer']}: highlight the concrete outcome without buzzwords or hype, and ask how their team currently handles that workflow"),
        ]

    # Retire dead angles (>=50 sends with 0 human positive replies) and prioritize proven winners
    winner_tag = None
    retired_tags = set()
    try:
        from core.revops_intel import revops_intel
        cid_scope = profile.get("campaign_id")
        retired_tags = set(revops_intel.get_retired_angles(min_sends=50, campaign_id=cid_scope))
        if is_water or cid_scope:
            winner_tag = revops_intel.get_winning_angle(min_replies=2, campaign_id=cid_scope)
    except Exception:
        winner_tag = None

    active_hypotheses = [h for h in named_hypotheses if h[0] not in retired_tags] or named_hypotheses

    selected = None
    if winner_tag and winner_tag not in retired_tags and (lead_idx % 4 != 0):
        for tag, desc in active_hypotheses:
            if tag == winner_tag:
                selected = (tag, desc)
                break
    if not selected:
        selected = active_hypotheses[lead_idx % len(active_hypotheses)]
    angle_tag, focus_angle = selected

    city_clean = (city or "").split(",")[0].strip()
    city_short = (city_clean or "local").lower()
    if len(city_short) > 18:
        city_short = city_short[:18].rsplit(" ", 1)[0].strip() or city_short[:18]
    if has_real_brand:
        noise_w = {"llc", "inc", "corp", "co", "ltd", "and", "of", "the", "a", "an", "&"}
        co_words = [
            w for w in re.sub(r"[,.;:!&/]+", " ", clean_company.lower()).split()
            if w not in noise_w and len(w) >= 2
        ]
        cand_two = " ".join(co_words[:2]) if co_words else ""
        if cand_two and len(cand_two) <= 22:
            co_short = cand_two
        elif co_words:
            co_short = co_words[0]
        else:
            co_short = city_short
        if len(co_short) <= 3:
            co_short = city_short
    else:
        co_short = city_short

    if is_water:
        subj_hints = [
            f"quick q - {city_short}",
            f"{city_short} after hours",
            f"{co_short} - {city_short}",
            f"{city_short} dispatch",
        ]
    elif is_ny27:
        ny_target = safe_first or prompt_company
        subj_hints = [
            f"Happy New Year 2027, {ny_target}",
            f"Happy New Year {ny_target}",
        ]
    elif is_job:
        subj_hints = [
            f"{co_short} engineering team",
            f"quick note - {co_short}",
            f"work at {co_short}",
        ]
    else:
        subj_hints = [
            f"quick q - {city_short}",
            f"{city_short} - {co_short}",
            f"question - {city_short}",
        ]
    default_subj_hint = sanitize_subject(
        subj_hints[lead_idx % len(subj_hints)],
        prompt_company,
        city=city_clean,
        preserve_case=preserve_subj_case,
    )

    target_role = icp or ("US water damage restoration business owner" if is_water else profile["icp"])
    safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", offer or profile["offer"]).strip()
    offer_hint = f"- Offer / Pitch Context (keep concise & zero hype): {safe_offer}\n" if safe_offer else ""
    signal_clean = (pitch_angle or "").strip()
    if any(b in signal_clean.lower() for b in ("active 202", "active 201", "verified 90-day")):
        signal_clean = ""
    intel_d = company_intel if isinstance(company_intel, dict) else {}
    facts_txt = "; ".join(str(x) for x in (intel_d.get("website_facts") or []) if str(x).strip())
    combined_signal = facts_txt or signal_clean
    signal_hint = f"- VERIFIED WEBSITE RESEARCH (MUST anchor opening sentence around a real detail from this — NEVER invent services or write generic filler): {combined_signal}\n" if combined_signal else ""
    kb_hint = f"\nOUTBOUND PLAYBOOK NOTES:\n{kb_principles[:420]}\n" if kb_principles else ""

    if is_water:
        clarity_rule = (
            "1. REAL FACT OPENER + FEAR FIRST + AREA EXCLUSIVITY: Sentence 1 MUST state one concrete verifiable fact about them. "
            "Sentence 2 MUST answer their biggest fear FIRST (nothing changes with their phone number or dispatcher, zero crew apps to install). "
            f"State calmly that we only work with one restoration company per area ({city_clean or 'their service area'}). "
            "(NEVER write 'Saw {Company} handles {service} in {City}', NEVER invent floods, NEVER claim you already wired their phone line)."
        )
        identity_rule = f'2. NEVER write "Saw {prompt_company} handles", "Noticed {prompt_company} offers", repeat "curious" twice, misspell the city ({city_clean or ""}), or say "instant chat widget", "SMS widget", "zero crew apps", "without disrupting your current workflow", "60-second look", "plain-text walkthrough", "plain text walkthrough", "plain-text example", "plain-text demo", "custom demo", "demo video", "money-back guarantee", "software builder", "developer", "slips through the cracks", "dial the next shop", "intake log", "capture flow", "text path", "1-tap", or "within 60 seconds".'
    elif is_ny27:
        ny_target = safe_first or prompt_company
        clarity_rule = (
            f"1. WARM NEW YEAR 2027 + GENUINE CS STUDENT & AI CONSULTANT NOTE: Open warmly wishing {ny_target} a Happy New Year 2027 so they genuinely feel good someone reached out to wish them well. "
            f"Introduce {sender_name} honestly as a Computer Science and Engineering student in college and an AI consultant. "
            f"Speak specifically to {prompt_company}'s workflows and site context (if present): say you would love to help solve {prompt_company}'s operational bottlenecks, implement practical AI in their business, "
            f"and build custom AI solutions tailored specifically to {prompt_company} and their needs to automate repetitive work so they gain more time with their family and freedom. "
            f"Tastefully mention that to start 2027 right, you are building for the first 5 businesses completely at no cost. End with ONE warm, low-pressure question."
        )
        identity_rule = '2. Do NOT squeeze into 30-40 words - write a natural, sincere 115-175 word message with zero links, zero spam hype, zero invented facts, and zero plumbing/missed-call restoration talk.'
        word_window = "115 to 175 words across 3-4 warm scannable paragraphs"
        subj_req_line = f'- Subject line MUST include their name ({ny_target}) and Happy New Year (e.g. "{default_subj_hint}")'
    elif is_job:
        clarity_rule = f"1. AUTHENTIC CANDIDATE VOICE: Write first-person as {sender_name} reaching out directly to {prompt_company}. Tie naturally to one real fact about their product/work, remove onboarding/ramp-up friction upfront, summarize {safe_offer} concisely with zero salesy fluff, and end with ONE easy question."
        identity_rule = f'2. NEVER write agency sales talk ("money-back guarantee", "missed-call SMS", "homeowner", "damage photo", "dispatch"), NEVER misspell {city_clean or "their city"}, and keep it humble, sharp, and genuine.'
        word_window = "70 to 105 words across 3 short scannable paragraphs"
        subj_req_line = f"- Subject requirement (2-4 strictly lowercase words INCLUDING their town '{city_short}' when known, no punctuation): \"{default_subj_hint}\""
    else:
        clarity_rule = f"1. REAL FACT + FEAR FIRST + 1 PER AREA + 1 EASY QUESTION: Sentence 1 opens with ONE verifiable fact about {prompt_company}. Sentence 2 removes their biggest adoption fear upfront (no workflow overhaul or lock-in). State calmly that we only work with one company per area ({city_clean or 'your area'}), explain {safe_offer} cleanly, and end with ONE easy question. NEVER invent missed-call SMS / water damage pitches unless in the offer."
        identity_rule = f'2. NEVER repeat an adjective twice, NEVER say "plain-text walkthrough", "money-back guarantee", "missed-call recovery" (unless in offer), "intake log", or "capture flow".'
        word_window = "70 to 105 words across 3 short scannable paragraphs"
        subj_req_line = f"- Subject requirement (2-4 strictly lowercase words INCLUDING their town '{city_short}' when known, no punctuation): \"{default_subj_hint}\""

    if is_water:
        word_window = "70 to 105 words across 3 short scannable paragraphs"
        subj_req_line = f"- Subject requirement (2-4 strictly lowercase words INCLUDING their town '{city_short}' when known, no punctuation): \"{default_subj_hint}\""

    prompt = f"""
Write a clear, substantive, high-reply human first-touch plain-text email ({word_window}, including greeting and "- {sender_name}" signature) from {sender_name} to a {target_role}.

PROSPECT:
- Exact greeting line to start with: "{greeting}"
{f"- Brand: {prompt_company}" if has_real_brand else "- Address 'your team' naturally without inventing a company name."}
- Town / City: {city_clean or 'Remote / Local'}
{offer_hint}{custom_rule_t1}{signal_hint}- Angle: {focus_angle}
{subj_req_line}
{kb_hint}{f"SECOND BRAIN ADAPTIVE MEMORY:\n{heuristics}" if heuristics else ""}

HIGH-REPLY RULES (CRITICAL):
{clarity_rule}
{identity_rule}
{"3. Write sincerely in 1st/2nd person ('I' and 'you'), avoid sales cliches, keep links/URLs out of the body, and close with ONE genuine question." if is_ny27 else "3. Open with one real fact, diffuse their biggest fear BEFORE explaining how it works in plain 1st/2nd person (\"I\" and \"you\"), note you only partner with one company per area (for B2B/restoration), and end with ONE easy question."}
4. Sound like a real person ({sender_name}) typing carefully in Gmail - plain ASCII hyphens '-' only (zero unicode em-dashes), zero flattery ("trusted partner", "top-notch"), and zero fabricated events or concrete numbers.
5. Plain text ONLY, ZERO URLs/links, zero dollar numbers, EXACTLY 1 question mark '?' at the end, and ALWAYS put "- {sender_name}" or "Wishing you the best,\n{sender_name}" on its own final signature line.
6. Return ONLY JSON with keys: "subject", "body".
"""
    if not skip_llm:
        try:
            from core.sales_qa_gate import FAKE_EVENT_REGEX
            res = await llm.generate_json(prompt, f"You write clear, natural human outreach emails with concrete clarity and zero fabricated events.")
            subj = sanitize_subject(res.get("subject", "") or default_subj_hint, clean_company, city=city_clean, preserve_case=preserve_subj_case)
            if (not is_ny27) and city_short and len(city_short) >= 4 and city_short not in subj and any(
                abs(len(w) - len(city_short)) <= 1 and w[:2] == city_short[:2] and w != city_short
                for w in subj.split()
            ):
                subj = default_subj_hint
            if subj in ("overflow calls", "missed calls", "quick question") or "flood" in subj.lower():
                subj = default_subj_hint
            raw_body = (res.get("body") or "").strip()
            stripped = _strip_leading_greeting(raw_body)
            if stripped != raw_body:
                if stripped and stripped[0].islower():
                    stripped = stripped[0].upper() + stripped[1:]
                raw_body = f"{greeting}\n\n{stripped}"
            elif raw_body and not raw_body.startswith(greeting):
                if raw_body[0].islower():
                    raw_body = raw_body[0].upper() + raw_body[1:]
                raw_body = f"{greeting}\n\n{raw_body}"
            body = sanitize_body(raw_body, max_words=max_w, sender_name=sender_name, max_words_cap=max_w)
            b_low = body.lower()
            body_no_sig = "\n".join(body.splitlines()[:-1]).lower() if len(body.splitlines()) > 2 else b_low
            has_mid_sig = any(tok in body_no_sig for tok in (f"- {sender_name.lower()}.", "- ansh.", "if they want to try", "concrete benefit for you"))
            has_dup_curious = b_low.count("curious") > 1
            common_bad_tokens = (
                "riverside st", "maple st", "main st", "you posted", "posted last week", "instagram post",
                "aurora award", "$497", "$99/mo", "i've helped companies", "i’ve helped companies",
                "walking out the door", "walking right out", "no strings attached", "pain right now",
                "i'm the founder at", "i’m the founder at", "i am the founder at", "aaron shepherd",
                "tied up on a job", "dial the next shop", "dialing the next shop", "smooth process for this",
                "automatic check-in text", "recent flood", "flood response", "river road", "storm that flooded",
                "since 18", "your 24/7 missed", "slips through the cracks", "slip through the cracks",
                "while a crew is already on site",
                "on my phone", "to my phone", "my cell",
                "currently live for", "live for a few", "helping crews in",
                "early test spots", "small tool", "tiny tool",
                "custom demo", "demo video", "money-back guarantee", "money back guarantee", "visual capture", "visual workflow",
                "ask one", "short conversational question", "your team's phone /", "crisp business-to-business note",
                "strict zero-lie", "for high reply rate", "straight to our team's dispatch",
                "plain-text walkthrough", "plain text walkthrough", "plain-text walk-through",
                "plain-text example", "plain text example", "plain-text demo",
                "handle 24/7 missed-call", "handle missed-call recovery", "cover missed-call recovery",
                "instant chat widget", "chat or sms widget", "sms widget",
                "hope you're doing well", "hope you are doing well", "missed call text to help",
                "dispatch clarity note", "highlight how voicemails", "explain how an automated",
                "active 2026 web presence", "active 2025 web presence", "verified 90-day",
                "step goal", "verified website detail", "i understand you've got",
                "where catching the first call matters",
            )
            mode_bad = False
            if is_water:
                mode_bad = any(t in b_low for t in ("software builder", "i am a developer", "i'm a developer"))
            else:
                mode_bad = any(t in b_low for t in ("homeowner", "damage photo", "water damage", "restoration crew", "dispatch phone"))
            false_247 = (intel_d.get("claims_247") is False) and ("advertise 24/7" in b_low or "highlight 24/7" in b_low or "your 24/7" in b_low)
            has_bad = (
                body.count("?") > 1
                or "{" in body
                or "}" in body
                or has_mid_sig
                or has_dup_curious
                or mode_bad
                or false_247
                or any(tok in b_low for tok in common_bad_tokens)
                or bool(FAKE_TEMPLATE_OPENER_RE.search(body))
            )
            has_fake_event = bool(FAKE_EVENT_REGEX.search(body))
            has_jargon = any(j in b_low for j in JARGON_PHRASES)
            min_llm_words = 85 if is_ny27 else (48 if is_water else 28)
            ny_ok = True if not is_ny27 else _is_valid_ny27_copy(subj, body, first_name=safe_first)
            if ny_ok and subj and body and len(body.split()) >= min_llm_words and "http" not in b_low and not has_bad and not has_fake_event and not has_jargon:
                return {"subject": subj, "body": body, "angle_tag": "new_year_2027" if is_ny27 else angle_tag}
        except Exception:
            pass

    concrete_fact = _extract_concrete_site_fact(
        signal_clean or pitch_angle,
        clean_company,
        city_clean,
        first_name=safe_first,
        is_water=is_water,
        company_intel=intel_d,
    )
    sig_hook = f"{concrete_fact} " if concrete_fact else ""
    if is_job:
        offer_bit = safe_offer[:130] if safe_offer else "shipping production Python, web automation, and AI agent systems end-to-end"
        fallbacks = [
            (
                default_subj_hint,
                f"{greeting}\n\n{sig_hook}I have been building {offer_bit} and wanted to reach out to {prompt_company} directly.\n\nOpen to a quick look at my work or sharing who leads engineering/internship hiring?\n\n- {sender_name}"
            ),
            (
                f"quick note - {co_short}",
                f"{greeting}\n\n{sig_hook}Reaching out because I focus on {offer_bit} and like how {prompt_company} approaches its product.\n\nWorth sending over a short link to my projects?\n\n- {sender_name}"
            ),
        ]
    elif is_ny27:
        ny_target = safe_first or prompt_company
        obs_bit = f" {concrete_fact}" if concrete_fact else ""
        fallbacks = [
            (
                f"Happy New Year 2027, {ny_target}",
                f"{greeting}\n\nHappy New Year 2027! Wanted to start the year on a warm note and genuinely wish you and everyone at {prompt_company} a great year ahead.{obs_bit}\n\nI'm {sender_name}, a Computer Science and Engineering student in college and an AI consultant. Looking ahead at 2027, I would love to help solve real operational bottlenecks inside {prompt_company}, implement practical AI in your business, and build custom solutions around your exact needs so the repetitive work runs itself - giving you more time with your family and true freedom.\n\nSince I'm starting the year fresh, I'm partnering with my first 5 business owners completely at no cost to prove real results first.\n\nIf you're open to it, what is one bottleneck at {prompt_company} you would love to automate this year?\n\nWishing you a great 2027,\n{sender_name}"
            ),
            (
                f"Happy New Year, {ny_target}",
                f"{greeting}\n\nHappy New Year 2027! Hope the start of your year is peaceful and bright at {prompt_company}.{obs_bit}\n\nI'm {sender_name}, a college Computer Science and Engineering student and AI consultant. I love stepping inside real businesses, spotting where manual busywork slows the owner down, and building custom AI solutions specifically around {prompt_company}'s workflow - automating bottlenecks so you get more time with your family and more freedom back in your week.\n\nTo start 2027 on the right foot, I'm helping my first 5 businesses completely at no cost.\n\nWhat is one repetitive part of running {prompt_company} you'd love off your plate in 2027?\n\nHappy New Year again,\n{sender_name}"
            ),
        ]
    elif not is_water:
        offer_bit = safe_offer[:130] if safe_offer else "a streamlined outbound and client conversion workflow"
        area_phrase = city_clean or "your market"
        pow_bit = (rules_t1.get("proof_of_work") or "").strip()[:140]
        pow_line = f" For context, {pow_bit}." if pow_bit else ""
        fallbacks = [
            (
                default_subj_hint,
                f"{greeting}\n\n{sig_hook}Nothing needs to change with your existing tools or team habits - {offer_bit} plugs right alongside what {prompt_company} already uses, and we only work with one company per area around {area_phrase}.{pow_line}\n\nOpen to seeing a quick example for {prompt_company}?\n\n- {sender_name}"
            ),
            (
                f"quick note - {city_short}",
                f"{greeting}\n\n{sig_hook}Zero migration lift or heavy contracts - we built this around {offer_bit} for {profile['icp']}{f' in {city_clean}' if city_clean else ''}, and take on one exclusive team per area.{pow_line}\n\nWorth sending two quick bullets, or covered cleanly right now?\n\n- {sender_name}"
            ),
        ]
    else:
        co_label = prompt_company if has_real_brand else f"your {city_clean or 'local'} crew"
        city_phrase = f" in {city_clean}" if city_clean else ""
        area_only = city_clean or "your service area"
        peer_open = sig_hook or f"{{Checked out|Looked through}} {co_label}'s site{city_phrase} and noticed callers still wait on voicemail when crews are on active jobs. "
        fallbacks = [
            (
                f"{co_short} - {city_short}",
                f"{greeting}\n\n{peer_open}Nothing changes with {co_label}'s existing phone number or dispatcher, and your crew installs zero new apps - it simply catches unanswered callers with a quick text for their street address and damage photos.\n\nWe only work with one restoration company per area around {area_only}. {{Open to a quick sample preview on your phone|Want to see a sample preview on your phone}}?\n\n- {sender_name}"
            ),
            (
                f"quick q - {city_short}",
                f"{greeting}\n\n{peer_open}Your phone number stays the same and field techs don't touch a thing, while missed night or busy-hour calls automatically text back for address and damage photos straight to dispatch.\n\nWe only partner with one team per market in {area_only}. {{Already answering every call live, or open to a quick look}}?\n\nThanks,\n{sender_name}"
            ),
            (
                f"{city_short} dispatch",
                f"{greeting}\n\n{peer_open}Zero new phone numbers or extra crew apps needed - it sits behind standard call forwarding so unanswered callers reply with their address and leak photos before calling someone else.\n\nI only work with one company per area around {area_only}. {{Worth seeing a 30-second sample on your cell}}?\n\n- {sender_name}"
            ),
            (
                f"{city_short} after hours",
                f"{greeting}\n\n{peer_open}There is zero contract lock-in and nothing changes with your main phone line - callers text back their street address and damage photos before trying another listing.\n\nWe keep {area_only} exclusive to one restoration team at a time. {{Open to a quick phone sample, or all set live 24/7}}?\n\n- {sender_name}"
            ),
        ]
    subj_fb, body_fb = fallbacks[lead_idx % len(fallbacks)]
    return {
        "subject": sanitize_subject(subj_fb, prompt_company, city=city_clean, preserve_case=preserve_subj_case),
        "body": sanitize_body(body_fb, max_words=max_w, sender_name=sender_name, max_words_cap=max_w),
        "angle_tag": "new_year_2027" if is_ny27 else angle_tag,
    }


generate_dynamic_touch1._is_real_touch1_fn = True


async def generate_touch1_batch(
    items: List[Dict[str, Any]],
    *,
    offer: Optional[str] = None,
    icp: Optional[str] = None,
    campaign_mode: Optional[str] = None,
    strategy_json: Any = None,
    base_idx: int = 0,
) -> List[Dict[str, str]]:
    """
    Quota-smart batched Touch 1 generator:
    Writes up to 5 deeply site-personalized, 1-of-1 emails in ONE single Groq 120B call
    (cutting daily LLM requests by ~80%), validating every email individually and falling
    back cleanly per item whenever any entry fails strict human-voice/safety rules.
    """
    if not items:
        return []
    if len(items) == 1:
        it = items[0]
        one = await generate_dynamic_touch1(
            company_name=it.get("company_name") or "your team",
            city=it.get("city") or "",
            decision_maker=it.get("decision_maker"),
            lead_idx=base_idx,
            offer=offer,
            icp=icp,
            pitch_angle=it.get("pitch_angle"),
            campaign_mode=campaign_mode,
            strategy_json=strategy_json,
            company_intel=it.get("company_intel"),
        )
        return [one]

    from core.campaign_profile import resolve_campaign_profile
    from core.campaign_media import extract_campaign_rules
    from core.sales_qa_gate import sales_qa_gate

    eff_strat = {"campaign_mode": campaign_mode} if (campaign_mode and not strategy_json) else strategy_json
    profile = resolve_campaign_profile(icp=icp or "", offer=offer or "", strategy_json=eff_strat)
    rules_b = extract_campaign_rules(eff_strat)
    b_parts = []
    if rules_b.get("why_now_hook"):
        b_parts.append(f"Why reaching out: {rules_b['why_now_hook']}")
    if rules_b.get("proof_of_work"):
        b_parts.append(f"Proof of work: {rules_b['proof_of_work']}")
    if rules_b.get("custom_copy_rules"):
        b_parts.append(rules_b["custom_copy_rules"])
    custom_rule_b = f"CAMPAIGN RULES: {' | '.join(b_parts)}\n" if b_parts else ""
    sender_name = profile["sender_name"]
    is_water = profile["is_restoration"]
    is_job = profile["is_job_search"]
    is_ny27 = bool(profile.get("new_year_2027"))
    max_w = int(profile.get("max_body_words") or 120)
    preserve_subj_case = bool(profile.get("preserve_subject_case"))
    safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", offer or profile["offer"]).strip()

    results_out: List[Optional[Dict[str, str]]] = [None] * len(items)
    chunk_size = 5
    for start in range(0, len(items), chunk_size):
        chunk = items[start:start + chunk_size]
        prospect_specs = []
        for offset, it in enumerate(chunk):
            c_raw = _normalize_company_label(it.get("company_name") or "") or "your team"
            s_first = _safe_first_name(it.get("decision_maker"), company_name=c_raw, allow_owner_in_brand=is_ny27)
            greet = _safe_company_greeting(c_raw, s_first)
            intel_d = it.get("company_intel") if isinstance(it.get("company_intel"), dict) else {}
            facts = [str(f).strip() for f in (intel_d.get("website_facts") or []) if str(f).strip()]
            raw_sig = (it.get("pitch_angle") or "").strip()
            if any(b in raw_sig.lower() for b in ("active 202", "active 201", "verified 90-day")):
                raw_sig = ""
            fact_str = "; ".join(facts) or raw_sig or f"Local website in {it.get('city') or 'area'}"
            prospect_specs.append({
                "idx": offset,
                "greeting": greet,
                "company": c_raw,
                "city": (it.get("city") or "Local").strip(),
                "site_facts": fact_str[:220],
            })

        area_rule = "" if (is_job or is_ny27) else "3. Answer their biggest fear FIRST upfront (nothing changes with their phone number, crew tools, or daily routine) AND tell them we only work with one company per area.\n"
        ny_batch_rules = (
            f"1. Start with exact 'greeting'. Open by warmly wishing them Happy New Year 2027 so they feel genuinely appreciated.\n"
            f"2. Mention {sender_name} is a Computer Science engineering student in college & AI consultant who wants to solve their company's bottlenecks, implement custom AI solutions specific to their business, and give them more family time & freedom.\n"
            f"3. Mention the first 5 businesses are helped completely at no cost. No 30-40 word cap (write a warm, clear 115-175 word message).\n"
            f"4. End cleanly with EXACTLY ONE easy question, zero URLs/links, zero invented facts.\n"
            f"5. Subject MUST contain their first name (from greeting) and Happy New Year (e.g. 'Happy New Year 2027, John'). End with '- {sender_name}'."
        ) if is_ny27 else (
            "1. Start with exact 'greeting'. Open Sentence 1 with ONE verifiable real fact from that prospect's 'site_facts' so it is unmistakably written only for THAT business (never reuse an opening sentence across two prospects).\n"
            "2. Zero lecturing ('when two lines ring', 'callers try the next listing'), zero fake claims ('I built a preview for you'), zero filler ('Hope you are doing well'), zero dollar amounts, zero HTML/links/URLs.\n"
            f"{area_rule}"
            "4. End cleanly with EXACTLY ONE easy question in 65-98 words total.\n"
            "5. Subject: 2-4 strictly lowercase words INCLUDING that prospect's town/city, no punctuation. End with '- " + sender_name + "'."
        )
        batch_prompt = (
            f"Write {len(chunk)} distinct, genuine 1-of-1 plain-text cold first emails from {sender_name}.\n"
            f"OFFER: {safe_offer}\nICP: {profile['icp']}\n"
            f"{custom_rule_b}"
            f"PROSPECTS JSON:\n{prospect_specs}\n\n"
            "STRICT RULES FOR EVERY SINGLE EMAIL:\n"
            f"{ny_batch_rules}\n"
            'Return ONLY JSON: {"emails": [{"idx": 0, "subject": "...", "body": "..."}, ...]}'
        )
        llm_map: Dict[int, Dict[str, Any]] = {}
        try:
            resp = await llm.generate_json(
                batch_prompt,
                f"You write natural 1-of-1 researched B2B emails as {sender_name} with zero templates or clichés.",
            )
            arr = resp.get("emails") if isinstance(resp, dict) else None
            if isinstance(arr, list):
                for entry in arr:
                    if isinstance(entry, dict) and entry.get("idx") is not None:
                        try:
                            llm_map[int(entry["idx"])] = entry
                        except Exception:
                            pass
        except Exception:
            llm_map = {}

        batch_still_has_llm = bool(llm_map)
        for offset, it in enumerate(chunk):
            global_i = start + offset
            c_raw = _normalize_company_label(it.get("company_name") or "") or "your team"
            s_first = _safe_first_name(it.get("decision_maker"), company_name=c_raw, allow_owner_in_brand=is_ny27)
            greet = _safe_company_greeting(c_raw, s_first)
            cand = llm_map.get(offset) or {}
            raw_b = str(cand.get("body") or "").strip()
            raw_s = sanitize_subject(str(cand.get("subject") or ""), c_raw, city=it.get("city") or "", preserve_case=preserve_subj_case)
            accepted = None
            if raw_b and "{" not in raw_b and "}" not in raw_b:
                stripped_b = _strip_leading_greeting(raw_b)
                if stripped_b != raw_b:
                    if stripped_b and stripped_b[0].islower():
                        stripped_b = stripped_b[0].upper() + stripped_b[1:]
                    raw_b = f"{greet}\n\n{stripped_b}"
                elif not raw_b.startswith(greet):
                    raw_b = f"{greet}\n\n{raw_b}"
                clean_b = sanitize_body(raw_b, max_words=max_w, sender_name=sender_name, max_words_cap=max_w)
                b_low = clean_b.lower()
                min_w = 48 if is_water else 28
                intel_d_item = it.get("company_intel") if isinstance(it.get("company_intel"), dict) else None
                qa_res = sales_qa_gate.grade_email(
                    raw_s,
                    clean_b,
                    step=1,
                    company_intel=intel_d_item,
                    max_words_override=max_w,
                    preserve_subject_case=preserve_subj_case,
                    max_exclamations=(2 if is_ny27 else 1),
                )
                ny_batch_ok = True if not is_ny27 else _is_valid_ny27_copy(raw_s, clean_b, first_name=s_first)
                if (
                    ny_batch_ok
                    and qa_res.get("passed")
                    and len(clean_b.split()) >= (85 if is_ny27 else min_w)
                    and clean_b.count("?") <= 1
                    and "http" not in b_low
                    and not FAKE_TEMPLATE_OPENER_RE.search(clean_b)
                    and not any(tok in b_low for tok in ("hope you're doing well", "missed call text to help", "highlight how", "dispatch clarity note", "active 2026 web presence"))
                ):
                    accepted = {
                        "subject": raw_s,
                        "body": clean_b,
                        "angle_tag": "new_year_2027" if is_ny27 else ("researched_1on1" if not is_job else "builder_proof"),
                    }
            if accepted is None:
                accepted = await generate_dynamic_touch1(
                    company_name=it.get("company_name") or "your team",
                    city=it.get("city") or "",
                    decision_maker=it.get("decision_maker"),
                    lead_idx=base_idx + global_i,
                    offer=offer,
                    icp=icp,
                    pitch_angle=it.get("pitch_angle"),
                    campaign_mode=campaign_mode,
                    strategy_json=strategy_json,
                    company_intel=it.get("company_intel"),
                    skip_llm=not batch_still_has_llm,
                )
            results_out[global_i] = accepted

    return [r for r in results_out if r is not None]
