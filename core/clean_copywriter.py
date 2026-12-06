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
            "restoration in ", "plumbing in ", " office",
        )
    ) or (low in ("macon", "peoria", "duluth", "akron", "chicago", "austin", "dallas", "atlanta", "about", "home", "contact", "services", "dry", "needs", "began", "stays"))
    if clean and 3 <= len(clean) <= 28 and not bad_company:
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
    """Enforces short 2-4 word casual internal-looking subject (Aaron Shepherd 3-word rule), lowercase, no spam punctuation."""
    clean = raw_subject.strip().lower()
    clean = re.sub(r'["\'!?:;]', '', clean)
    clean = re.sub(r'\s+', ' ', clean)
    
    # Strip canned cold cliches
    clean = re.sub(r'\b(quick question|partnership opportunity|quick inquiry|introduction)\b', '', clean).strip()
    clean = re.sub(r'\s+', ' ', clean)

    if len(clean) > 36:
        clean = clean[:36].rsplit(' ', 1)[0]
    
    # If empty or 1 short word, build a crisp 2-3 word internal subject
    if len(clean) < 5 or len(clean.split()) < 2:
        clean = f"emergency dispatch {company_name.lower()}"[:32]
        
    return clean

def sanitize_body(body: str, max_words: int = 100) -> str:
    """Strips URLs, markdown links, banned cliches, expands spintax, and enforces word count strictly <= 100 words."""
    # Hard cap of 100 words maximum across all outreach touches
    max_words = min(max_words, 100)
    text = spin_text(body.strip())
    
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

    # Strip any trailing personal sign-offs (e.g. Best,\nAnsh, Aaron, - Ansh) to prevent ESP fingerprinting & persona leaks
    text = re.sub(r'(?i)\n*(warm\s+regards|best\s+regards|best|sincerely|cheers|regards)[\s,]*(-?\s*(?:ansh|aaron)|\s*growth\s*partner|\s*team)?\s*$', '', text).strip()
    text = re.sub(r'(?i)\n*(?:-\s*)?(?:ansh|aaron)\s*$', '', text).strip()

    # Clean double spaces/blank lines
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

    # 1. Sanitize Subject Line
    raw_subj = result.get("subject", f"quick question {company_name}")
    subject = sanitize_subject(raw_subj, company_name)

    # 2. Clean Direct Value-First Fallbacks (zero lies, zero jargon, 100% honest)
    touch1_body = (
        f"{salutation}\n\n"
        f"Quick honest note — I built a simple tool that sits behind a {ind_key} shop's main phone number. "
        f"When a late or busy-hour call goes unanswered, it texts the homeowner in seconds for their address and a photo straight to your cell.\n\n"
        f"Open to a 20-second clip of how it looks, or already covered cleanly?"
    )

    fallbacks = {
        1: touch1_body,
        2: f"{salutation}\n\nQuick follow-up — instead of emergency callers hanging up on voicemail or waiting on hold, your existing number texts them back immediately to grab their address and a damage photo.\n\nWorth sending a 20-second clip to see firsthand?",
        3: f"{salutation}\n\nSet up takes ~48 hours behind your current call forwarding—zero new phone numbers for customers and zero apps for your techs.\n\nOpen to taking a quick look, or already set cleanly?",
        4: f"{salutation}\n\nHappy to break down in two lines over email how crews wire missed-call texts behind their main number so after-hours jobs don't walk. Worth sending, or all set at {company_name}?",
        5: f"Closing the loop here for {company_name}. If catching missed after-hours calls ever moves up the list, feel free to reply anytime."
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
        aaron_kb = kb_dir / "aaron_shepherd_demand_mining_playbook.md"
        if aaron_kb.exists():
            kb_principles = aaron_kb.read_text(encoding="utf-8", errors="ignore")[:900]
    except Exception:
        pass

    if is_water:
        named_hypotheses = [
            ("live_phone_test", f"plain-spoken note to {prompt_company}: explain concisely that you built a missed-call text helper behind a shop's existing line so emergency callers immediately get a text asking for their address and a damage photo straight to the contractor's own on-call phone, and end with ONE question offering a quick working sample sent to them so they can test it—zero call needed"),
            ("overflow_gap_direct", f"direct founder note to {prompt_company} in {city}: note plainly that when late or busy-hour water calls miss live pickup, your tool texts callers back off their existing number for address + photo straight to their dispatch phone before they call another shop, and end with ONE single question asking 'Worth seeing a quick preview, or do your lines answer every ring live?'"),
            ("zero_app_backup_net", f"respectful peer note positioning it purely as an overflow safety net (not replacing dispatchers or answering services): wires behind existing call forwarding (~48h setup, keeps their current number, zero crew apps), and ask ONE question: 'Open to a 2-line breakdown for {prompt_company}, or already covered cleanly?'"),
            ("beta_builder_open", f"honest early-builder note for {prompt_company}: you built an automated missed-call photo + address texting layer behind a shop's main line and are opening early test spots for independent shops—offer to spin up a custom preview using {prompt_company}'s info so they can judge it in 20 seconds (NEVER claim existing live users or crews in a state!), and ask ONE question: 'Open to seeing one, or happy with how intake runs right now?'"),
        ]
    else:
        named_hypotheses = [
            ("generic_overflow_check", f"direct, honest note to {prompt_company} explaining {offer or 'missed-call text intake'} behind their existing phone line and asking if they'd like a quick working preview or are already covered cleanly"),
            ("generic_booking_helper", f"concise founder note asking if late or busy-hour inquiries at {prompt_company} in {city} ever hit voicemail and offering a quick 2-line look"),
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

    city_short = (city or "local").lower()[:14].strip()
    co_short = (clean_company.lower()[:16].strip() if has_real_brand else city_short)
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
Write a clear, natural, honest first-touch cold email (up to 100 words max — no need to cramp, aim naturally around 55 to 95 words if helpful) from a practical software builder to a {target_role}.

PROSPECT:
- Exact greeting line to start with: "{greeting}"
{f"- Brand: {prompt_company}" if has_real_brand else "- Write directly in 1st person ('I built...') addressing 'your team'—NEVER say 'This team in [City] built...' or invent a shop name."}
- City: {city}
{offer_hint}{signal_hint}- Angle: {focus_angle}
- Subject style example (make unique to this company/city, 2-4 lowercase words, NO 'flood' lies, no punctuation): "{default_subj_hint}"

{f"SECOND BRAIN ADAPTIVE MEMORY:\n{heuristics}" if heuristics else ""}

CRITICAL RULES FOR HIGH REPLY RATE & TRUST:
1. Stay at or under 100 words MAX (natural 45-90 words is ideal — clear, direct, and easy to skim on a phone). Sound like a practical software builder speaking 1-on-1—NEVER templated, NEVER survey trivia. Start the body sentence with a capital letter.
2. WRITE FRESH & END WITH ONE SINGLE QUESTION: Follow the selected Angle above with your own natural wording—NEVER clone canned templates across emails, and NEVER stack two questions in one email (end with ONE clear, low-friction yes/no question so replying takes 2 seconds). Always say details go straight to "your phone" / "your on-call team's phone" (NEVER say "on my phone" or "to my phone"!).
3. STRICT ZERO-LIE RULE: NEVER invent recent storms, recent city floods, River Road, downtown emergencies, social media posts, awards, or claim they "handled a flood last week"! Only state verified facts from Real Site Detail above if present (and never copy promotional history like "since 1830"). Avoid awkward possessives like "Props's".
4. STRICTLY FORBIDDEN CLICHES & JARGON: NEVER use "YourShop", "YourTeam", "slips through the cracks", "when a call comes in after hours while a crew is already on site", "when your techs are tied up on a job", "dial the next shop on Google", "automatic check-in text", "intake log", "capture flow", "dispatch ticket", "photo text-back", "smooth process", "Ask because", "I'm the founder at", or "Aaron". Do not start the body with a placeholder company header like "YourShop, City.".
5. Zero URLs/links, zero dollar amounts, zero calendar/meeting push, zero personal sign-offs ("Best,", "Ansh").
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
            ))
        )
        has_fake_event = bool(FAKE_EVENT_REGEX.search(body))
        has_jargon = any(j in b_low for j in JARGON_PHRASES)
        if subj and body and len(body.split()) >= 22 and "http" not in b_low and not has_bad and not has_fake_event and not has_jargon:
            return {"subject": subj, "body": body, "angle_tag": angle_tag}
    except Exception:
        pass

    is_water_fb = (not icp) or any(k in (icp or "").lower() for k in ("water", "restoration", "flood", "mitigation"))
    if not is_water_fb and offer:
        fallbacks = [
            (
                default_subj_hint,
                f"{greeting}\n\nQuick note — I built a simple tool that texts missed callers back in seconds so you catch their info instead of losing leads to voicemail. Worth a quick 2-line look for {prompt_company}, or already covered?"
            ),
        ]
    else:
        fallbacks = [
            (
                f"{co_short} dispatch",
                f"{greeting}\n\nI built a simple missed-call text helper that sits behind a restoration line—if an emergency call goes unanswered, the homeowner immediately gets a text from your existing number asking for their address and a damage photo.\n\nHappy to send a quick working sample for {prompt_company} so you can see how it feels on a phone—open to a look?"
            ),
            (
                f"quick q - {co_short}",
                f"{greeting}\n\nWhen late or busy-hour emergency calls at {prompt_company} roll to voicemail, my tool triggers an automatic text off your own number so callers reply with their address and a photo right away.\n\nWorth checking a short preview, or do your staff answer every call live?"
            ),
            (
                f"{city_short} after hours",
                f"{greeting}\n\nQuick note—I’m opening a few early setups to wire missed-call photo + address texting behind an independent restoration team's existing forwarding (~48 hours, zero crew apps).\n\nWant me to share a 2-line breakdown for {prompt_company}, or already set cleanly?"
            ),
            (
                f"question for {co_short}",
                f"{greeting}\n\nI build software for emergency crews—made a small overflow backup where missed callers get a fast text off your current business number to send their street address and a water photo straight to your on-call cell.\n\nOpen to seeing a custom example for {prompt_company}, or covered there right now?"
            ),
        ]
    subj_fb, body_fb = fallbacks[lead_idx % len(fallbacks)]
    return {
        "subject": sanitize_subject(subj_fb, prompt_company),
        "body": sanitize_body(body_fb, max_words=100),
        "angle_tag": angle_tag,
    }
