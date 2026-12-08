import re
import random
from typing import Dict, Any, Optional, Tuple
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
    "privacy", "policy", "terms", "copyright", "licensed", "insured", "bonded",
    "certified", "nearby",
    "needs", "need", "began", "begin", "begins", "stays", "stay", "want", "wants",
    "gets", "get", "uses", "use", "keeps", "keep", "makes", "make", "helps", "help",
    "handles", "handle", "provides", "provide", "serves", "serve", "starts", "start",
    "runs", "run", "offers", "offer", "works", "work", "looks", "look", "takes",
    "take", "goes", "comes", "every", "someone", "anyone", "nobody", "people",
    "locale", "request", "default", "homeowner", "resident", "wordpress", "elementor",
    "theme", "widget", "schema", "estimates", "quote", "quotes", "general",
}


def _safe_first_name(decision_maker: Optional[str]) -> str:
    """Extracts a clean human first name only if it looks like a real person name."""
    raw = (decision_maker or "").strip()
    if not raw:
        return ""
    tokens = [re.sub(r"[^a-zA-Z.]", "", t) for t in raw.split() if t]
    if not tokens:
        return ""
    if tokens[0].lower() in ("dr.", "doctor") and len(tokens) >= 2:
        cand = tokens[1]
        if cand.isalpha() and 2 <= len(cand) <= 16 and cand.lower() not in BAD_NAME_TOKENS:
            return f"Dr. {cand.capitalize()}"
    first = tokens[0]
    if not first.isalpha() or not (2 <= len(first) <= 13):
        return ""
    if re.search(r"[a-z][A-Z]", first) or any(tok.isupper() for tok in tokens if len(tok) > 2):
        return ""
    f_low = first.lower()
    if f_low in BAD_NAME_TOKENS or any(sub in f_low for sub in ("form", "ship", "funding", "info", "modal", "wrapper", "btn", "widget")):
        return ""
    if any(t.lower() in ("yemailform", "document", "operated", "ship", "shipfundinginfo") for t in tokens):
        return ""
    return first.capitalize()


def _safe_company_greeting(company_name: str, first_name: str = "") -> str:
    if first_name:
        return f"Hi {first_name},"
    clean = (company_name or "").strip()
    low = clean.lower()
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
        )
    ) or (low in ("macon", "peoria", "duluth", "akron", "chicago", "austin", "dallas", "atlanta", "about", "home", "contact", "services", "dry", "needs", "began", "stays", "request an"))
    is_domain_like = any(tld in low for tld in (".com", ".net", ".org", ".io", ".co", ".us"))
    is_city_state = bool(re.match(r"^[a-z .'-]+,\s*[a-z]{2}$", low))
    is_unspaced_slug = len(clean) >= 14 and " " not in clean and (
        len(clean) >= 18 or any(k in low for k in ("water", "flood", "mold", "restoration", "damage", "cleanup", "frenchdrain"))
    )
    if clean and 3 <= len(clean) <= 28 and not bad_company and not is_domain_like and not is_city_state and not is_unspaced_slug:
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

def sanitize_subject(raw_subject: str, company_name: str) -> str:
    """Enforces short 2-5 word casual internal-looking subject, lowercase, no spam punctuation, never slicing mid-word."""
    clean = (raw_subject or "").strip().lower()
    clean = re.sub(r'["\'!?:;]', '', clean)
    clean = re.sub(r'\s+', ' ', clean)
    
    # Strip canned cold cliches
    clean = re.sub(r'\b(quick question|partnership opportunity|quick inquiry|introduction)\b', '', clean).strip()
    clean = re.sub(r'\s+', ' ', clean)

    if len(clean) > 40:
        clean = clean[:40].rsplit(' ', 1)[0].strip()
    
    # If empty or 1 short word, build a crisp 2-3 word internal subject without cutting words mid-token
    if len(clean) < 5 or len(clean.split()) < 2:
        co_words = [w for w in re.sub(r'[,.;:!&]+', ' ', company_name.lower()).split() if w not in ("llc", "inc", "corp", "co", "ltd")]
        co_tag = " ".join(co_words[:2]) if co_words else "dispatch"
        if len(co_tag) > 20 and co_words:
            co_tag = co_words[0]
        clean = f"emergency dispatch {co_tag}".strip()
        if len(clean) > 38:
            clean = clean[:38].rsplit(' ', 1)[0].strip()
        
    return clean

def sanitize_body(body: str, max_words: int = 100) -> str:
    """Strips URLs, markdown links, banned cliches, expands spintax, and enforces word count strictly <= 100 words."""
    # Hard cap of 100 words maximum across all outreach touches
    max_words = min(max_words, 100)
    text = spin_text((body or "").strip())
    
    # Strip markdown links [text](url) -> text
    text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
    # Strip raw URLs to protect deliverability in Email #1
    text = re.sub(r'https?://\S+', '', text)
    text = re.sub(r'www\.\S+', '', text)
    
    # Clean up banned cliches
    for phrase in BANNED_PHRASES:
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        text = pattern.sub('', text)

    # Strip hallucinated form/page claims (e.g. "8 fields", "3 subpages", "12 steps")
    text = re.sub(r'\b\d+\s+(fields|sub-?pages|screens)\b', 'the current intake', text, flags=re.IGNORECASE)
    text = re.sub(r'\ban\s+(caller|call|homeowner|missed|shop|crew|team)\b', r'a \1', text, flags=re.IGNORECASE)

    # Strip any trailing personal sign-offs or unresolved LLM signature placeholders to prevent ESP fingerprinting
    text = re.sub(r'(?im)\n*\[\s*(?:your|sender|my)?\s*name\s*\]\s*$', '', text).strip()
    text = re.sub(r'(?i)\n*(warm\s+regards|best\s+regards|thanks|thank\s+you|best|sincerely|cheers|regards)[\s,.:]*(-?\s*(?:ansh|aaron|\[[^\]]+\])|\s*growth\s*partner|\s*team)?\s*$', '', text).strip()
    text = re.sub(r'(?i)\n*(?:-\s*)?(?:ansh|aaron)\s*$', '', text).strip()

    # Clean malformed plural possessives (e.g., "Crawlspaces's" -> "Crawlspaces'", "Props's" -> "Props'")
    text = re.sub(r"([A-Za-z]+s)['’]s\b", r"\1'", text)
    # Fix accidental capital after horizontal-space comma splice only (NEVER collapse \n\n after salutation!)
    text = re.sub(r",[ \t]+(Our|We|When|Rather|Whenever|Instead)\b", lambda m: ", " + m.group(1).lower(), text)

    # Clean double spaces/blank lines and punctuation artifacts
    text = re.sub(r'\s*,\s*\.', '.', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]+', ' ', text).strip()
    
    words = text.split()
    if len(words) > max_words:
        trimmed = " ".join(words[:max_words])
        last_period = max(trimmed.rfind('.'), trimmed.rfind('?'))
        if last_period > len(trimmed) // 2:
            text = trimmed[:last_period + 1]
        else:
            text = trimmed + "..."
            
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
    extra_context: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Generates the Gold-Standard 5-Touch High-Converting Sequence:
    - Dynamically adapts to ANY industry via LLM intelligence (zero hardcoded dictionaries).
    - Subject: strictly 20-38 characters, casual, lowercase.
    - Touch 1 (Day 1): 30 to 42 words max. Pattern interrupt + observation + zero-friction permission CTA. Zero links.
    - Touch 2 (Day 3 / +2 days): The Specific Detail angle (15-25 words).
    - Touch 3 (Day 7 / +4 days): The Peer Benchmark & Social Proof angle (20-30 words).
    - Touch 4 (Day 11 / +4 days): The Micro-Asset / Screenshot Offer (15-25 words).
    - Touch 5 (Day 15 / +4 days): The Clean Polite Breakup (15-25 words).
    """
    clean_domain = website.replace("https://", "").replace("http://", "").replace("www.", "").split("/")[0]
    
    # 0. Dynamic LLM Industry Intelligence (Zero hardcoding, works for all 10,000+ industries)
    ind_profile = await resolve_industry_intelligence(icp, company_name, offer)
    ind_key = ind_profile.get("industry_name", "local business")
    client_noun = ind_profile.get("client_term", "visitors")
    friction_noun = ind_profile.get("friction_element", "intake form")
    peer_benchmark_text = ind_profile.get("peer_benchmark", "Most top teams in your area have shifted to instant mobile self-scheduling")
    asset_name_text = ind_profile.get("asset_name", "the 1-tap mobile mockup")
    solution_desc_text = ind_profile.get("solution_desc", "schedule directly without waiting for a callback")

    # Parse decision maker name safely (never use HTML tokens or generic words as names)
    first_name = _safe_first_name(decision_maker)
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

    # Fetch live heuristics from Second Brain (Groq Reinforcement Learning Loop)
    from core.feedback_loop import second_brain
    second_brain_directives = second_brain.get_second_brain_heuristics()

    prompt = f"""
You are the world's elite B2B cold outreach copywriter (25%+ reply rate, 0% spam score).

Write an ideal 5-touch plain-text email sequence tailored specifically for the {ind_key.upper()} industry:
- Target Company: {company_name} (Domain: {clean_domain})
- Target Industry: {ind_key.title()} (Audience: {client_noun})
- Salutation: "{salutation}"
- Specific Friction Discovered: {detected_pain if has_deep_data else f'Mobile {friction_noun} friction'}
- Industry Native Solution: {solution_desc_text}
- Industry Peer Benchmark: {peer_benchmark_text}
- Micro-Asset Ready: {asset_name_text}
- Verified Data Available: {"Yes (use verified details)" if (has_name or has_deep_data) else "Sparse (use clean natural observation without inventing numbers)"}
- Our Agency Offer: {offer}
- Target ICP: {icp or ind_key}
- Strategic Copy Angle: {angle_instructions}
{f"- SECOND BRAIN OPTIMIZATION DIRECTIVES:\n{second_brain_directives}" if second_brain_directives else ""}

WORD COUNT & OUTCOME COPY RULES:
1. Speak as a trusted peer in the {ind_key} space — plain everyday business English, NEVER technical jargon (NEVER say "intake log", "photo text-backs", "dispatch ticket", "capture flow", "workflow", or "our system works quietly").
2. Talk about the REAL BUSINESS OUTCOME they achieve (catching urgent missed emergency calls with homeowner address & damage photo straight to their phone instead of losing them to voicemail or on-hold drop-offs — NEVER invent specific dollar losses).
3. WORD COUNT BUDGET (UP TO 100 WORDS): Write naturally and genuinely without cramping sentences.
   - Touch 1 (Day 1): 65 to 95 words max (strict ceiling 100 words). Clear outcome + simple explanation of how it runs behind their current number + easy low-friction question or live sample text offer. Zero links.
   - Touch 2 (Day 3): 45 to 80 words max (up to 100 words). Explain what the homeowner experiences and the revenue outcome.
   - Touch 3 (Day 7): 45 to 80 words max (up to 100 words). Local peer benchmark: {peer_benchmark_text}.
   - Touch 4 (Day 11): 45 to 80 words max (up to 100 words). Offer to send a live test text to their phone so they can judge it firsthand. Do NOT ask for a meeting/call or promise video.
   - Touch 5 (Day 15): 25 to 55 words max. Clean, respectful breakup.
4. STRICT PROHIBITIONS (NEVER WRITE THESE):
   - ZERO lecturing the prospect about their business (NEVER say 'studies show', 'most mobile traffic bounces').
   - ZERO fake agency case study brags (NEVER say 'we helped a similar practice' or 'in week one we rescued').
   - ZERO invented claims (NEVER invent '8 fields across 3 sub-pages').
   - ZERO corporate cliches (no 'synergy', 'game-changer', 'guaranteed').
   - ZERO links or attachments in Touch 1.
   - ZERO personal sign-offs or sender names (no 'Warm regards, Ansh', 'Best, Ansh', or '- Ansh'). End directly on the CTA question or closing sentence.
5. Touches 2 to 5 are threaded follow-ups (Re: {{subject}}). Never write "just bumping this" or "did you see my email".

TOUCH REQUIREMENTS:
- "subject": 20 to 38 characters max, strictly lowercase, no punctuation (e.g. "mobile intake on {company_name.lower()[:15]}").
- "step_1": (Day 1 — 60 to 95 words) Modest observation + calm everyday explanation of the customer outcome + zero-pressure question with an easy out.
- "step_2": (Day 3 — 45 to 80 words) Quiet note explaining why missed callers rarely leave voicemails and how an immediate text from their existing line protects the job.
- "step_3": (Day 7 — 45 to 80 words) Conversational note matching peer reality without bragging ({peer_benchmark_text}).
- "step_4": (Day 11 — 45 to 80 words) Gentle check-in offering to explain in two lines over email or send a quick example, no pressure or call push.
- "step_5": (Day 15 — 25 to 55 words) Warm, respectful closing note leaving the door open.

Return a valid JSON object with keys:
"subject", "step_1", "step_2", "step_3", "step_4", "step_5"
"""

    system_prompt = f"You write genuine, persuasive 65-95 word plain-English emails for {ind_key} owners focused on real business outcomes (saved jobs & revenue), with zero technical jargon."

    result = await llm.generate_json(prompt, system_prompt)
    if not isinstance(result, dict):
        result = {}

    # 1. Sanitize Subject Line
    raw_subj = str(result.get("subject") or f"quick question {company_name}")
    subject = sanitize_subject(raw_subj, company_name)

    # 2. Clean Direct Commercial Outcome Fallbacks (zero developer-speak, zero lies, clear service offer)
    touch1_body = (
        f"{salutation}\n\n"
        f"We help {ind_key} teams turn unanswered emergency calls into booked jobs—whenever a call hits voicemail or waits on hold, the caller immediately gets a text for their address and a damage photo sent straight to your dispatch phone.\n\n"
        f"Open to seeing how this would work for {company_name}, or is every call answered live?"
    )

    fallbacks = {
        1: touch1_body,
        2: f"{salutation}\n\nQuick follow-up — instead of emergency callers hanging up on voicemail or dialing another company, our missed-call text service automatically gathers their address and damage photo straight to your dispatch cell.\n\nWorth sending over a quick preview for {company_name}?",
        3: f"{salutation}\n\nWe set this up completely done-for-you around your existing business phone line—no number changes for callers and nothing extra for your crew in the field.\n\nOpen to exploring an overflow net for busy nights, or already covered cleanly?",
        4: f"{salutation}\n\nHappy to put together a quick example with {company_name}'s details so you can see the homeowner text firsthand before jumping on any call. Fair to send that over?",
        5: f"Closing the loop here for {company_name}. If capturing missed after-hours calls ever becomes a priority, feel free to reply anytime."
    }

    steps = {"subject": subject}
    for s in range(1, 6):
        key = f"step_{s}"
        alt_key = f"day_{s}"
        raw_content = result.get(key) or result.get(alt_key) or ""
        raw_content = raw_content.strip()

        if not raw_content or len(raw_content.split()) < 5:
            raw_content = fallbacks[s]

        # In Touch 1, normalize salutation so it never drops the name or uses malformed greetings
        if s == 1 and raw_content:
            match = re.match(r'^(Hi|Hey|Hello|Dear)\s+[^,\n]+,\s*(.*)', raw_content, re.IGNORECASE | re.DOTALL)
            if match:
                remainder = match.group(2).strip()
                raw_content = f"{salutation}\n\n{remainder}"
            elif not raw_content.startswith(salutation):
                raw_content = f"{salutation}\n\n{raw_content}"

        # Allow genuine, well-crafted emails up to 100 words across touches
        clean_text = sanitize_body(raw_content, max_words=100)
        steps[key] = clean_text
        # Backward compatibility alias
        steps[f"day_{s}"] = clean_text

    return steps


async def generate_dynamic_touch1(
    company_name: str,
    city: str,
    decision_maker: Optional[str] = None,
    lead_idx: int = 0,
    offer: Optional[str] = None,
    icp: Optional[str] = None,
    pitch_angle: Optional[str] = None,
) -> Dict[str, str]:
    """
    Adaptive Touch 1 generator used by lead replenishment:
    Reads live SecondBrainOS learnings so subject styles and opening angles
    evolve continuously instead of repeating one hardcoded template forever.
    """
    from config import settings
    from core.feedback_loop import second_brain

    clean_company = company_name.replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "").strip() or "your team"
    safe_first = _safe_first_name(decision_maker)
    greeting = _safe_company_greeting(clean_company, safe_first)
    has_real_brand = _safe_company_greeting(clean_company, "") != "Hi there,"
    prompt_company = clean_company if has_real_brand else "your team"
    is_water = (not icp) or any(k in (icp or "").lower() for k in ("water", "restoration", "flood", "mitigation"))
    heuristics = second_brain.get_second_brain_heuristics() if is_water else ""

    # Load distilled principles from knowledge_base/ playbooks
    kb_principles = ""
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
            ("missed_job_recovery", f"crisp business-to-business note to {prompt_company}: when emergency calls hit voicemail or hold after hours, the homeowner gets an immediate text off their existing line asking for their address and a damage photo straight to {prompt_company}'s dispatch—ask ONE short conversational question: 'How are you catching missed emergency calls right now, or does someone answer every ring live?'"),
            ("ready_to_book_intake", f"practical peer note to {prompt_company} in {city}: when callers with flooding can't reach someone live, they call the next company instead of leaving voicemail; texting them automatically from your existing line captures the street address and photo straight to your crew—ask ONE easy yes/no question: 'Worth testing on a quick 10-minute call this week, or is every incoming call answered live?'"),
            ("concurrent_emergency", f"short direct note to {prompt_company}: when two emergency water jobs come in at once or calls spill over after midnight, an automatic missed-call text from your current number collects the address and damage photo for dispatch with zero new crew apps—ask ONE question: 'Would seeing how that works on your current phone line be useful, or all covered?'"),
            ("done_for_you_overflow", f"respectful partner note framing our service strictly as done-for-you overflow coverage around {prompt_company}'s current office phone (zero number changes, nothing for field techs to install)—ask ONE light question inviting a reply: 'Open to hearing how other independent restoration shops handle unanswered after-hours calls, or already airtight?'"),
        ]
    else:
        named_hypotheses = [
            ("generic_overflow_check", f"direct business note to {prompt_company} offering our {offer or 'missed-call follow-up service'} so unanswered callers send back their details by text automatically off their current number, ending with ONE clean binary question asking if worth a brief look"),
            ("generic_booking_helper", f"concise service-provider note asking if late or busy-hour inquiries at {prompt_company} in {city} ever go to voicemail and whether seeing how automated text follow-up captures them would be worthwhile"),
        ]

    # Multi-Armed Bandit Exploitation (75%) / Exploration (25%) when a winning angle emerges
    winner_tag = None
    try:
        from core.revops_intel import revops_intel
        winner_tag = revops_intel.get_winning_angle(min_replies=3)
    except Exception:
        winner_tag = None

    selected = None
    if winner_tag and (lead_idx % 4 != 0):
        for tag, desc in named_hypotheses:
            if tag == winner_tag:
                selected = (tag, desc)
                break
    if not selected:
        selected = named_hypotheses[lead_idx % len(named_hypotheses)]
    angle_tag, focus_angle = selected

    city_short = (city or "local").split(",")[0].lower().strip() or "local"
    if len(city_short) > 18:
        city_short = city_short[:18].rsplit(" ", 1)[0].strip() or city_short[:18]
    if has_real_brand:
        co_words = [w for w in re.sub(r"[,.;:!&]+", " ", clean_company.lower()).split() if w not in ("llc", "inc", "corp", "co", "ltd")]
        co_short = " ".join(co_words[:2]) if len(" ".join(co_words[:2])) <= 22 else (co_words[0] if co_words else city_short)
    else:
        co_short = city_short
    subj_hints = [
        f"{co_short} dispatch",
        f"quick q - {co_short}",
        f"{city_short} after hours",
        f"question for {co_short}",
    ]
    default_subj_hint = sanitize_subject(subj_hints[lead_idx % len(subj_hints)], prompt_company)

    target_role = icp or "US water damage restoration business owner"
    safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", offer).strip() if offer else ""
    offer_hint = f"- Context (background only, DO NOT pitch features yet): {safe_offer}\n" if safe_offer else ""
    signal_hint = f"- Real Site Detail (mention naturally if relevant): {pitch_angle}\n" if pitch_angle else ""
    prompt = f"""
Write a clear, confident, natural first-touch B2B email (up to 100 words max — aim naturally around 55 to 90 words) from a restoration missed-call recovery service provider to a {target_role}.

PROSPECT:
- Exact greeting line to start with: "{greeting}"
{f"- Brand: {prompt_company}" if has_real_brand else "- Address 'your team' naturally without inventing a company name."}
- City: {city}
{offer_hint}{signal_hint}- Angle: {focus_angle}
- Subject style example (make unique to this company/city, 2-4 lowercase words, NO 'flood' lies, no punctuation): "{default_subj_hint}"

{f"SECOND BRAIN ADAPTIVE MEMORY:\n{heuristics}" if heuristics else ""}

CRITICAL RULES FOR HIGH REPLY RATE & COMMERCIAL CLARITY:
1. Keep it concise and conversational (45 to 80 words total — grown-up B2B peer tone). Make it clear you run a done-for-you missed-call recovery service off their existing office number, never claiming to be a "developer", "software builder", or hobbyist offering "early test spots" for a "small tool".
2. NO UNINVITED DEMO VIDEOS OR GUARANTEE SPAM: NEVER offer to send a "custom demo", "demo video", or write "30-day money-back guarantee" in cold email #1. Explain the outcome in plain English (unanswered calls trigger an immediate text off their current line so the homeowner sends their street address + damage photo to dispatch) and end with ONE simple question starting a conversation. Always say "your team's phone" / "your dispatch cell" (never "my phone").
3. STRICT ZERO-LIE RULE: NEVER invent recent storms, recent city floods, River Road, downtown emergencies, social media posts, awards, existing client counts, or fake case studies! Only state verified facts from Real Site Detail above if present. Avoid awkward possessives like "Props's".
4. STRICTLY FORBIDDEN CLICHES & SELF-SABOTAGE: NEVER use "custom demo", "demo video", "money-back guarantee", "visual capture", "software builder", "developer", "small tool", "tiny layer", "early test spots", "wires behind", "48-hour setup", "YourShop", "YourTeam", "slips through the cracks", "when a call comes in after hours while a crew is already on site", "dial the next shop on Google", "intake log", "capture flow", "dispatch ticket", "Ask because", or "Aaron".
5. Zero URLs/links, zero dollar amounts, zero calendar links, zero personal sign-offs ("Best,", "Ansh").
6. Return ONLY JSON with keys: "subject", "body".
"""
    try:
        from core.sales_qa_gate import FAKE_EVENT_REGEX
        res = await llm.generate_json(prompt, "You write clear, natural human B2B cold emails (up to 100 words max) with real value and zero fabricated events.")
        subj = sanitize_subject(res.get("subject", "") or default_subj_hint, clean_company)
        if subj in ("overflow calls", "missed calls", "quick question") or "flood" in subj:
            subj = default_subj_hint
        raw_body = (res.get("body") or "").strip()
        g_match = re.match(r'^(Hi|Hey|Hello|Dear)\s+[^,\n]+,\s*(.*)', raw_body, re.IGNORECASE | re.DOTALL)
        if g_match:
            rem = g_match.group(2).strip()
            if rem and rem[0].islower():
                rem = rem[0].upper() + rem[1:]
            raw_body = f"{greeting}\n\n{rem}"
        elif raw_body and not raw_body.startswith(greeting):
            if raw_body[0].islower():
                raw_body = raw_body[0].upper() + raw_body[1:]
            raw_body = f"{greeting}\n\n{raw_body}"
        body = sanitize_body(raw_body, max_words=100)
        b_low = body.lower()
        has_bad = (
            body.count("?") > 1
            or any(tok in b_low for tok in (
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
                "software builder", "i am a developer", "i'm a developer", "early test spots", "small tool", "tiny tool",
                "custom demo", "demo video", "money-back guarantee", "money back guarantee", "visual capture", "visual workflow",
                "ask one", "short conversational question", "your team's phone /", "crisp business-to-business note",
                "strict zero-lie", "for high reply rate", "straight to our team's dispatch",
            ))
        )
        has_fake_event = bool(FAKE_EVENT_REGEX.search(body))
        has_jargon = any(j in b_low for j in JARGON_PHRASES)
        if subj and body and len(body.split()) >= 22 and "http" not in b_low and not has_bad and not has_fake_event and not has_jargon:
            return {"subject": subj, "body": body, "angle_tag": angle_tag}
    except Exception:
        pass

    is_water_fb = (not icp) or any(k in (icp or "").lower() for k in ("water", "restoration", "flood", "mitigation"))
    sig_clean = re.sub(r"^(?:we\s+)?(?:provide|provides|offer|offers|specialize\s+in|specializes\s+in)\s+", "", (pitch_angle or "").strip().rstrip("."), flags=re.IGNORECASE).strip()
    sig_ok = bool(sig_clean and len(sig_clean) <= 95 and has_real_brand and not any(b in sig_clean.lower() for b in ("since 18", "since 19", "flood", "riverside")))
    sig_hook = (
        f"{{Saw {prompt_company} covers {sig_clean.lower()} in {city}|Noticing {prompt_company}'s {sig_clean.lower()} service in {city}}}. "
        if sig_ok
        else ""
    )
    calls_at = f"at {prompt_company} " if has_real_brand else ""
    if not is_water_fb and offer:
        fallbacks = [
            (
                default_subj_hint,
                f"{greeting}\n\n{sig_hook}{{We help|Our team helps}} local operators turn {{missed|unanswered}} calls into booked jobs via automatic SMS follow-up off your existing phone line.\n\n{{Worth a quick 10-minute look this week for|How are missed calls handled today at}} {prompt_company}?"
            ),
        ]
    else:
        fallbacks = [
            (
                f"{co_short} dispatch",
                f"{greeting}\n\n{sig_hook}When an emergency water call rings out after hours {calls_at}or hits voicemail while crews are busy, we trigger an automatic text from your existing line asking for their street address and a damage photo straight to your dispatch cell.\n\n{{How are you catching unanswered after-hours calls today|Does someone pick up every incoming call live}}?"
            ),
            (
                f"quick q - {co_short}",
                f"{greeting}\n\n{sig_hook}{{When late or busy-hour calls|When overflow emergency calls}} {calls_at}go unanswered, homeowners rarely wait on voicemail. Our done-for-you text follow-up off your current number collects their address and photo {{before calling elsewhere|so dispatch can call back ready to book}}.\n\n{{Open to a quick look at how this runs|Does your team already answer 100% live}}?"
            ),
            (
                f"{city_short} after hours",
                f"{greeting}\n\n{sig_hook}We help restoration teams capture after-hours water jobs by replying automatically from their existing business line so missed callers text back their address and a quick photo—zero number changes or new apps for field crews.\n\n{{Worth testing on a quick 10-minute call for|How does {prompt_company} handle overflow calls right now for}} {prompt_company}?"
            ),
            (
                f"question for {co_short}",
                f"{greeting}\n\n{sig_hook}{{Instead of letting|Rather than letting}} unanswered {city} emergency calls hang up on hold, our service texts the homeowner immediately off your current line for their address and a damage photo.\n\n{{Open to hearing how this fits your line|Already completely covered after hours}}?"
            ),
        ]
    subj_fb, body_fb = fallbacks[lead_idx % len(fallbacks)]
    return {
        "subject": sanitize_subject(subj_fb, prompt_company),
        "body": sanitize_body(body_fb, max_words=100),
        "angle_tag": angle_tag,
    }
