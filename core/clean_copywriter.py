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
            "locator", "free ", "comprehensive ",
        )
    )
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
2. Talk about the REAL BUSINESS OUTCOME they achieve (e.g., not losing a $4,000-$8,000 emergency job to the next company on Google when a call gets missed after hours or while the crew is on a job).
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

    # 2. Master Spintax Fallbacks (100% Industry-tailored, peer-to-peer, zero preachiness, non-salesy)
    touch1_body = (
        f"{salutation}\n\n"
        f"Saw your crew handles 24/7 {ind_key} in your area.\n\n"
        f"Quick question—when after-hours calls come in while your team is already tied up on a job, what happens to the caller? Does it roll to an answering service or straight to your cell?\n\n"
        f"Put together a simple way for local teams to text those callers back in seconds and lock down their photos before they call around.\n\n"
        f"Worth a quick look?"
    )

    fallbacks = {
        1: touch1_body,
        2: "Hey,\n\nQuick follow up—the main issue we see is callers hanging up if a line rings out after hours. Happy to share how the intake routes to your cell if helpful.",
        3: "Hey,\n\nMost local restoration teams have shifted to instant text-back intake so crews on job sites don't lose emergency calls. Thought of your team.",
        4: f"Hey,\n\nHappy to share in two lines how crews wire missed-call texts behind their existing number so jobs don't walk. Worth explaining over email, or already happy with your after-hours setup for {company_name}?",
        5: f"Closing the loop on this for {company_name}. If you ever want to capture after-hours calls down the road, feel free to reach back out. All the best!"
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
            ("after_hours_live_check", f"ultra-short curiosity question asking whether after-hours emergency water calls at {clean_company} go to a live dispatcher or roll to voicemail"),
            ("concurrent_emergency", f"brief peer question asking how {clean_company} handles a second incoming water-loss call while technicians are already on-site extracting"),
            ("voicemail_dropoff_short", "short casual note observing that flooded homeowners rarely leave voicemails and asking if overflow is already covered live"),
            ("call_backup_builder", f"honest 2-sentence software-builder check asking if busy-hour call capture is even a bottleneck for {clean_company} around {city}"),
        ]
    else:
        named_hypotheses = [
            ("generic_overflow_check", f"ultra-short peer question on whether busy-hour calls at {clean_company} hit voicemail or get answered live, referencing {offer or 'call coverage'}"),
            ("generic_booking_helper", f"concise 2-sentence note asking how {clean_company} captures after-hours inquiries in {city}"),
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

    co_short = clean_company.lower()[:16].strip()
    city_short = (city or "local").lower()[:14].strip()
    subj_hints = [
        f"{co_short} dispatch",
        f"quick q - {co_short}",
        f"{city_short} after hours",
        f"question for {co_short}",
    ]
    default_subj_hint = sanitize_subject(subj_hints[lead_idx % len(subj_hints)], clean_company)

    target_role = icp or "US water damage restoration business owner"
    safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", offer).strip() if offer else ""
    offer_hint = f"- Context (background only, DO NOT pitch features yet): {safe_offer}\n" if safe_offer else ""
    signal_hint = f"- Real Site Detail (mention naturally if relevant): {pitch_angle}\n" if pitch_angle else ""
    prompt = f"""
Write a short, plain, natural first-touch email (35 to 55 words MAX) from a small software builder to a {target_role}.

PROSPECT:
- Exact greeting line to start with: "{greeting}"
- Company: {clean_company}
- City: {city}
{offer_hint}{signal_hint}- Question angle: {focus_angle}
- Subject style example (make unique to this company/city, 2-4 lowercase words, no punctuation): "{default_subj_hint}"

{f"SECOND BRAIN ADAPTIVE MEMORY:\n{heuristics}" if heuristics else ""}

CRITICAL RULES FOR HIGH REPLY RATE:
1. Keep it strictly 35 to 55 words (never over 65 words). Sound like a real person typing on a phone — NOT a marketer!
2. Do NOT pitch features ("We help crews send an automatic check-in text...", "share their address and photos") in Touch 1 — ONLY ask ONE clear, genuine question about how they handle missed/after-hours calls.
3. STRICTLY FORBIDDEN CLICHES: NEVER use "when your techs are tied up on a job", "dial the next shop on Google", "dialing the next shop", "automatic check-in text", "Totally fine if you already have a smooth process", "busy moments right now", "busy overflow right now", "I'm the founder at", or "Aaron".
4. Zero links, zero dollar amounts, zero meeting/calendar requests, zero sign-offs ("Best,", "Aaron", "Ansh").
5. Subject line: MUST mention part of company name or city (never generic "overflow calls" alone).
6. Return ONLY JSON with keys: "subject", "body".
"""
    try:
        res = await llm.generate_json(prompt, "You write ultra-concise 35-55 word human cold emails that get replies without sounding templated.")
        subj = sanitize_subject(res.get("subject", "") or default_subj_hint, clean_company)
        if subj in ("overflow calls", "missed calls", "quick question"):
            subj = default_subj_hint
        raw_body = (res.get("body") or "").strip()
        g_match = re.match(r'^(Hi|Hey|Hello|Dear)\s+[^,\n]+,\s*(.*)', raw_body, re.IGNORECASE | re.DOTALL)
        if g_match:
            raw_body = f"{greeting}\n\n{g_match.group(2).strip()}"
        elif raw_body and not raw_body.startswith(greeting):
            raw_body = f"{greeting}\n\n{raw_body}"
        body = sanitize_body(raw_body, max_words=68)
        b_low = body.lower()
        has_bad = any(tok in b_low for tok in (
            "riverside st", "maple st", "main st", "you posted", "posted last week", "instagram post",
            "aurora award", "$497", "$99/mo", "i've helped companies", "i’ve helped companies",
            "walking out the door", "walking right out", "no strings attached", "pain right now",
            "i'm the founder at", "i’m the founder at", "i am the founder at", "aaron shepherd",
            "tied up on a job", "dial the next shop", "dialing the next shop", "smooth process for this",
            "automatic check-in text",
        ))
        has_jargon = any(j in b_low for j in JARGON_PHRASES)
        if subj and body and len(body.split()) >= 20 and "http" not in b_low and not has_bad and not has_jargon:
            return {"subject": subj, "body": body, "angle_tag": angle_tag}
    except Exception:
        pass

    is_water_fb = (not icp) or any(k in (icp or "").lower() for k in ("water", "restoration", "flood", "mitigation"))
    if not is_water_fb and offer:
        fallbacks = [
            (
                default_subj_hint,
                f"{greeting}\n\nQuick question for {clean_company} in {city} — when urgent customer calls come in after hours, does someone pick up live or do they usually go to voicemail?"
            ),
        ]
    else:
        fallbacks = [
            (
                f"{co_short} after hours",
                f"{greeting}\n\nQuick question on your {city} line — when a homeowner gets water in their house late at night, does someone answer live or does it roll to voicemail?\n\nCurious how independent restoration crews handle late calls without a full call center."
            ),
            (
                f"quick q - {co_short}",
                f"{greeting}\n\nSaw your shop covers water emergencies around {city}. When two urgent jobs come in while your guys are already on-site, how are you catching the second call?"
            ),
            (
                f"{city_short} dispatch - {co_short[:10]}",
                f"{greeting}\n\nAsk because I built a simple missed-call text backup for small restoration crews — do after-hours calls ever slip through at {clean_company}, or is everything already staffed 24/7?"
            ),
        ]
    subj_fb, body_fb = fallbacks[lead_idx % len(fallbacks)]
    return {
        "subject": sanitize_subject(subj_fb, clean_company),
        "body": sanitize_body(body_fb, max_words=68),
        "angle_tag": angle_tag,
    }
