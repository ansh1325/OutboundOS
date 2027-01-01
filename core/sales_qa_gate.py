import re
from typing import Dict, Any, List, Optional, Tuple

SPAM_TRIGGER_PHRASES = (
    "100% free",
    "act now",
    "risk-free",
    "risk free",
    "guaranteed",
    "guarantee",
    "limited time",
    "click here",
    "buy now",
    "order now",
    "winner",
    "congratulations",
    "make money",
    "earn extra",
    "no obligation",
    "once in a lifetime",
    "unsubscribe here",
)

HALLUCINATION_PHRASES = (
    "riverside st",
    "riverside ave",
    "on riverside",
    "maple st",
    "main st",
    "aurora award",
    "water regs",
    "you posted",
    "posted last week",
    "instagram post",
    "flood cleanup you posted",
    "flood cleanup post",
    "saw your post",
    "noticed your recent",
    "congrats on",
    "chandler leak response",
    "i'm the founder at",
    "i’m the founder at",
    "i am the founder at",
    "currently live for",
    "live for a few",
    "found a issue",
    "found an issue with the",
    "highlight how voicemails",
    "dispatch clarity note",
    "explain how an automated",
    "active 2026 web presence",
    "verified 90-day live site activity",
    "hope you're doing well",
    "missed call text to help with",
    "step goal",
    "verified website detail",
    "i understand you've got",
    "i understand you have 24/7",
    "where catching the first call matters",
    "zero commitment to preview this",
    "andgeneralcontracting",
    "andgas",
)

JARGON_PHRASES = (
    "intake log",
    "dispatch ticket",
    "intake data",
    "photo text-back",
    "photo & address text path",
    "capture flow",
    "our system works quietly",
    "already extracted on a job",
    "plain-text walkthrough",
    "plain text walkthrough",
    "plain-text walk-through",
    "plain-text example",
    "plain text example",
    "plain-text demo",
    "handle 24/7 missed-call",
    "handle missed-call recovery",
)

PUSHY_SALES_PHRASES = (
    "walking out the door",
    "walking right out",
    "leaving money on the table",
    "no strings attached",
    "pain right now",
    "skyrocket",
    "i'd love to send",
    "i’d love to send",
    "$4,000-$8,000",
    "$4,000‑$8,000",
    "dial the next shop on google",
    "dialing the next shop on google",
    "smooth process for this",
    "thought from my end",
    "custom demo",
    "money-back guarantee",
    "closing this file",
    "within 60 seconds",
    "dispatcher is the bottleneck",
    "visual capture",
    "plain-text demo",
    "ask one",
    "conversational question:",
    "your team's phone /",
)

BAD_GREETING_TOKENS = (
    "›",
    "»",
    "document",
    "yemailform",
    "operated",
    "ship and",
    "contact emergency",
    "24 hour",
    "24/7",
    "drains &",
    "water heaters",
    "master plumber",
    "about us",
    "iicrc",
    "global locator",
    "sewage ",
    "crawl space",
    "free local",
    "flooded basement",
    "basement waterproofing",
    "water damage ",
    "plumbers in ",
    "plumbing in ",
    "concrete contractor",
    "water, fire",
    "drypro",
    "#1 ",
    "storm damage",
    "flood & storm",
    "mitigation &",
    "orlando office",
    "restoration in ",
    "emergency plumber",
    "waterproofing consultant",
    "macon,",
)

FAKE_EVENT_REGEX = re.compile(
    r"(?:"
    r"\b(?:saw|noticed|after|with|following|during|about|tackled)\b.{0,50}\b(?:recent|last\s+week|downtown|20\d{2}|river\s+road)\b.{0,40}\b(?:flood|flooding|storm|cleanup|response)\b"
    r"|\b(?:saw|noticed|tracked|caught|watched)\b.{0,55}\b(?:flood|flooding|storm|pipe|burst|leak|water\s+damage)\b.{0,45}\b(?:last\s+week|yesterday|this\s+week|recently|over\s+the\s+weekend)\b"
    r"|\b(?:noticed|saw)\s+[a-z0-9 &.\-]{2,40}\s+offers\s+[a-z0-9 &.\-]{2,40}\s+provides\b"
    r"|\brecent\s+(?:[a-z]+\s+){0,3}(?:flood|flooding|storm|water\s+response)\b"
    r"|\bflood(?:ing)?\s+(?:in|that\s+hit)\s+[a-z]{3,}\b"
    r"|\b(?:storm|flooding)\s+that\s+flooded\b"
    r"|\bhow\s+our\s+line\s+works\b"
    r"|\byour\s+24/7\s+missed[- ]call\b"
    r"|\bsince\s+18\d\d,\s+you"
    r"|^\s*(?:hi|hey|hello)[^,\n]*,?\s*\r?\n+ask\s+because\b"
    r")",
    re.IGNORECASE,
)

CORRUPT_SINGLE_SALUTATION_RE = re.compile(
    r"^(?:hi|hey|hello|dear)\s+(?:is|on|of|in|at|to|by|for|with|from|before|after|"
    r"sent|thanks|thank|regards|sincerely|cheers|fwd|re|get|wrote|"
    r"name|title|id|knew|occupied|free|document|same|about|the|your|our|owner|team|"
    r"admin|contact|founder|none|unknown|nearby|local|water|drypro|pro|plumber|restoration)\s*,",
    re.IGNORECASE,
)


def _find_bad_greeting(first_line: str) -> Optional[str]:
    low = (first_line or "").strip().lower()
    if not low:
        return None
    if CORRUPT_SINGLE_SALUTATION_RE.match(low):
        return "corrupt_first_name"
    salutation = low.split(",", 1)[0] if "," in low else low[:50]
    m_single = re.match(r"^(?:hi|hey|hello|dear)\s+([a-z]+)$", salutation.strip(), re.IGNORECASE)
    if m_single:
        from core.clean_copywriter import BAD_NAME_TOKENS
        tok_low = m_single.group(1).lower()
        if tok_low != "there" and tok_low in BAD_NAME_TOKENS:
            return f"corrupt_first_name:{tok_low}"
    if re.search(r"(?:https?://|\bwww\.)|[a-z0-9-]+\.(?:com|net|org|io|co|biz|us|info)\b", salutation):
        return "raw_domain_greeting"
    m_team = re.match(r"^(?:hi|hey|hello)\s+(.+?)\s+team$", (first_line or "").strip().split(",", 1)[0].strip(), re.IGNORECASE)
    if m_team:
        from core.clean_copywriter import is_valid_company_brand
        if not is_valid_company_brand(m_team.group(1)):
            return f"invalid_company:{m_team.group(1).lower()}"
    for bg in BAD_GREETING_TOKENS:
        if bg in salutation:
            return bg
    return None

PLACEHOLDER_PATTERN = re.compile(
    r"\[(?:first\s*name|name|company(?:\s*name)?|city|your\s*name|sender\s*name|insert[^\]]*)\]"
    r"|\{(?:first_name|name|company(?:_name)?|city|sender_name)\}",
    re.IGNORECASE,
)

FAKE_TEMPLATE_OPENER_RE = re.compile(
    r"\b(?:saw|noticed)\s+.{2,45}?\s+(?:handles|offers|provides)\s+.{2,65}?\s+in\s+[A-Z][a-z]+",
    re.IGNORECASE,
)


class SalesQAGate:
    """
    VP of Sales Pre-Send QA & Deliverability Gate:
    Audits every cold Touch 1-5 email before SMTP dispatch for:
    - Spam trigger phrases, excessive exclamation marks, and ALL-CAPS shouting
    - Unresolved template placeholders ([First Name], {company})
    - Fabricated street/social-post hallucinations
    - Word count ceiling (Touch 1-5 <= 100 words max)
    """

    def grade_email(
        self,
        subject: str,
        body: str,
        step: int = 1,
        company_intel: Optional[Dict[str, Any]] = None,
        max_words_override: Optional[int] = None,
        preserve_subject_case: bool = False,
        max_exclamations: int = 1,
    ) -> Dict[str, Any]:
        subj = (subject or "").strip()
        txt = (body or "").strip()
        low_all = f"{subj}\n{txt}".lower()

        issues: List[str] = []
        score = 100

        if not subj:
            issues.append("missing_subject")
            score -= 30
        if not txt:
            issues.append("empty_body")
            return {"score": 0, "passed": False, "issues": issues}

        # 1. Placeholders & corrupted scraped greetings
        if PLACEHOLDER_PATTERN.search(subj) or PLACEHOLDER_PATTERN.search(txt):
            issues.append("unresolved_placeholder")
            score -= 40
        first_line = txt.splitlines()[0] if txt.splitlines() else ""
        bad_bg = _find_bad_greeting(first_line)
        if bad_bg:
            issues.append(f"bad_greeting:{bad_bg}")
            score -= 60

        # 2. Fabricated hallucinations & robotic jargon
        for h in HALLUCINATION_PHRASES:
            if h in low_all:
                issues.append(f"hallucination:{h}")
                score -= 50
        if isinstance(company_intel, dict) and company_intel.get("claims_247") is False:
            if any(p in low_all for p in ("advertise 24/7", "highlight 24/7", "highlights 24/7", "24/7 emergency")):
                issues.append("hallucination:unverified_247_claim")
                score -= 55
        if FAKE_EVENT_REGEX.search(txt):
            issues.append("hallucination:fake_event_or_broken_copy")
            score -= 55
        if FAKE_TEMPLATE_OPENER_RE.search(txt):
            issues.append("hallucination:fake_template_opener")
            score -= 55
        for j in JARGON_PHRASES:
            if j in low_all:
                issues.append(f"jargon:{j}")
                score -= 35
        for extra_j in ("carrier-grade", "eliminating missed-call revenue"):
            if extra_j in low_all and extra_j not in JARGON_PHRASES:
                issues.append(f"jargon:{extra_j}")
                score -= 35
        for p in PUSHY_SALES_PHRASES:
            if p in low_all:
                issues.append(f"pushy_sales:{p}")
                score -= 20
        if "$497" in low_all or "$99" in low_all or "$97" in low_all or "1-time setup" in low_all or "one-time setup" in low_all:
            issues.append("uninvited_pricing_in_cold_touch")
            score -= 40

        # 3. Spam trigger words in cold emails
        for sp in SPAM_TRIGGER_PHRASES:
            if sp in low_all:
                issues.append(f"spam_phrase:{sp}")
                score -= 20

        # 4. Exclamation / ALL CAPS / raw URLs
        allowed_excl = max(1, int(max_exclamations or 1))
        if txt.count("!") > allowed_excl or "!!" in txt:
            issues.append("excessive_exclamation")
            score -= 10
        caps_words = [w for w in re.findall(r"\b[A-Z]{5,}\b", txt) if w not in ("HVAC", "WATER", "CRM", "SMS", "ASAP")]
        if len(caps_words) >= 2:
            issues.append("all_caps_shouting")
            score -= 15
        if re.search(r"https?://|\bwww\.|mailto:|\b[a-z0-9\-]+\.(?:com|net|org|io|co|us|ai|app)/\S+", txt, re.IGNORECASE):
            issues.append("cold_url_in_body")
            score -= 45
        if re.search(r"<\s*(?:a|div|p|span|img|br|html|body|table|tracking)\b[^>]*>", txt, re.IGNORECASE):
            issues.append("html_markup_in_cold_email")
            score -= 45
        if subj and (not preserve_subject_case) and subj != subj.lower():
            issues.append("uppercase_in_subject")
            score -= 10
        if step in (1, 2, 3) and txt.count("?") != 1:
            issues.append("question_count_not_one")
            score -= 15

        # 5. Word count ceiling (Touch 1 allows up to 125 words by default, or campaign max_words_override)
        words = len(txt.split())
        default_limit = 125 if step == 1 else 100
        max_words = max(default_limit, int(max_words_override)) if max_words_override else default_limit
        if words > max_words:
            issues.append(f"too_long:{words}_words")
            score -= 15

        score = max(0, score)
        critical = any(
            i.startswith(("hallucination:", "unresolved_placeholder", "empty_body", "missing_subject", "cold_url_in_body", "html_markup_in_cold_email"))
            for i in issues
        )
        passed = (score >= 70) and not critical
        return {"score": score, "passed": passed, "issues": issues, "word_count": words}

    def sanitize_deterministic(
        self,
        subject: str,
        body: str,
        company_name: str = "your team",
        sender_name: str = "Ansh",
        mode: str = "missed_call_restoration",
        preserve_subject_case: bool = False,
    ) -> Tuple[str, str]:
        """Fast deterministic cleanup of placeholders, URLs, and spam punctuation."""
        eff_sender = (sender_name or "Ansh").strip() or "Ansh"
        esc_sender = re.escape(eff_sender)
        is_restoration = (mode or "missed_call_restoration").strip().lower() == "missed_call_restoration"
        subj = (subject or "").strip()
        txt = (body or "").strip()

        # Replace unresolved placeholders
        subj = re.sub(r"\[Company(?:\s*Name)?\]|\{company(?:_name)?\}", company_name, subj, flags=re.IGNORECASE)
        txt = re.sub(r"\[Company(?:\s*Name)?\]|\{company(?:_name)?\}", company_name, txt, flags=re.IGNORECASE)
        txt = re.sub(r"\[First\s*Name\]|\{first_name\}|\[Name\]|\{name\}", "there", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\[Your\s*Name\]|\{sender_name\}", eff_sender, txt, flags=re.IGNORECASE)

        # Remove generic fake mail-merge template openers ('Saw X handles Y in City.')
        txt = re.sub(
            r"\b(?:Saw|Noticed)\s+[^.\n]{2,55}?\s+(?:handles|offers|provides)\s+[^.\n]{2,70}?\s+in\s+[A-Z][a-zA-Z\s]{2,25}\.\s*",
            "",
            txt,
            flags=re.IGNORECASE,
        )
        # Remove broken domain salutations BEFORE stripping www./https links in body
        lines = txt.splitlines()
        if lines and _find_bad_greeting(lines[0]):
            first_line = lines[0]
            comma_idx = first_line.find(",")
            if comma_idx != -1:
                lines[0] = "Hi there," + first_line[comma_idx + 1:]
            else:
                lines[0] = "Hi there,"
            txt = "\n".join(lines).strip()

        # Remove raw URLs/HTML tags in cold body, lowercase subject unless preserved, normalize dashes
        if not preserve_subject_case:
            subj = subj.lower()
        txt = re.sub(r"<img\b[^>]*>", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.IGNORECASE)
        txt = re.sub(r"</?(?:p|div|span|b|strong|i|em|u|a|html|body|table|tr|td)\b[^>]*>", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"mailto:\S+|https?://\S+|\bwww\.\S+", "", txt, flags=re.IGNORECASE).strip()
        txt = txt.replace("\u2014", " - ").replace("\u2013", "-").replace("\u2011", "-")
        txt = re.sub(r"!{2,}", ".", txt)
        # Fix smashed scraped company strings if leaked into body
        txt = re.sub(r"\bAndgeneralcontracting\b", "& General Contracting", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\bAndgas\b", "& Gas", txt, flags=re.IGNORECASE)
        # Strip leaked placeholder persona signature ("Aaron")
        txt = re.sub(r"(?i)\n*(?:-\s*)?aaron\s*$", "", txt).strip()
        # Repair broken 'I help › water keep...' only on restoration campaigns; remove broken artifact otherwise
        if is_restoration:
            txt = re.sub(r"\bI help (?:›\s*)?water keep\b", "I help local restoration teams keep", txt, flags=re.IGNORECASE)
        else:
            txt = re.sub(r"\bI help (?:›\s*)?water keep\b", "I help teams keep", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\bplain[- ]text\s+(?:walk[- ]?through|example|demo)\b", "quick walkthrough", txt, flags=re.IGNORECASE)

        # Clean any remaining stray inline "- <sender>" signatures
        txt = re.sub(rf"[ \t]+(-\s*(?:{esc_sender}|Ansh))\s*$", r"\n\n\1", txt)
        sender_first = eff_sender.split()[0].lower()
        tail_low = "\n".join(txt.splitlines()[-2:]).lower()
        if txt and eff_sender.lower() not in tail_low and sender_first not in tail_low and "ansh" not in tail_low:
            txt = f"{txt}\n\n- {eff_sender}"
        return subj, txt

    async def ensure_send_ready(
        self,
        subject: str,
        body: str,
        step: int = 1,
        company_name: str = "your team",
        sender_name: str = "Ansh",
        mode: str = "missed_call_restoration",
        offer: str = "",
        icp: str = "",
        company_intel: Optional[Dict[str, Any]] = None,
        max_words_override: Optional[int] = None,
        preserve_subject_case: bool = False,
        max_exclamations: int = 1,
    ) -> Tuple[str, str, Dict[str, Any]]:
        """Grades copy and runs deterministic cleanup + optional LLM tighten if QA fails."""
        eff_sender = (sender_name or "Ansh").strip() or "Ansh"
        eff_mode = (mode or "missed_call_restoration").strip().lower()
        subj, txt = self.sanitize_deterministic(
            subject,
            body,
            company_name=company_name,
            sender_name=eff_sender,
            mode=eff_mode,
            preserve_subject_case=preserve_subject_case,
        )
        report = self.grade_email(
            subj,
            txt,
            step=step,
            company_intel=company_intel,
            max_words_override=max_words_override,
            preserve_subject_case=preserve_subject_case,
            max_exclamations=max_exclamations,
        )
        if report["passed"]:
            return subj, txt, report

        if eff_mode == "job_search":
            voice_rule = (
                f"- Keep it crisp and sincere (35 to 75 words max): write like {eff_sender} reaching out directly to a founder/hiring engineer "
                f"focused on {offer or 'shipping production systems'}, ending with '- {eff_sender}'. Zero agency pricing, zero missed-call pitches, end with ONE simple question.\n"
            )
        elif eff_mode == "general_b2b":
            word_target = f"up to {int(max_words_override)} words max" if max_words_override else "35 to 75 words max"
            voice_rule = (
                f"- Keep it warm and human ({word_target}): speak directly like {eff_sender} offering {offer or 'a practical B2B workflow improvement'} "
                f"to {icp or company_name}, ending with '- {eff_sender}'. NEVER mention water damage, homeowners, or missed-call SMS unless stated in the offer, and end with ONE simple question.\n"
            )
        else:
            voice_rule = (
                f"- Keep it crisp and human (35 to 75 words max): speak directly like {eff_sender} to a business owner catching unanswered callers' street addresses & damage photos straight to dispatch, "
                f"ending with casual '- {eff_sender}'. Never say 'developer'/'software builder'/'small tool', NEVER mention 'custom demo', 'within 60 seconds', or 'money-back guarantee', and end with ONE simple question.\n"
            )

        # If critical hallucination, jargon, or low score, attempt 1-shot LLM outcome rewrite
        try:
            from core.llm_client import llm
            prompt = (
                f"Rewrite this cold outreach Touch {step} email for {company_name} so it is 100% honest, clear, conversational, and high-reply.\n"
                f"Issues found: {', '.join(report['issues'])}\n"
                f"Original Subject: {subj}\n"
                f"Original Body:\n{txt}\n\n"
                f"Rules:\n"
                f"- Plain text only, zero URLs/links, zero spam words, zero unicode em-dashes.\n"
                f"{voice_rule}"
                f"- ZERO jargon ('intake log', 'dispatch ticket', 'capture flow', 'photo text-back', 'our system works quietly', 'plain-text walkthrough').\n"
                f"- STRICT ZERO-LIE RULE: NEVER invent floods, storms, cleanups, dates, streets, or awards.\n"
                f'Return ONLY JSON: {{"subject": "...", "body": "..."}}'
            )
            fixed = await llm.generate_json(
                prompt,
                "You are a VP of Sales editing cold outreach for maximum reply rate and zero spam triggers.",
            )
            if isinstance(fixed, dict) and fixed.get("body"):
                new_subj, new_txt = self.sanitize_deterministic(
                    fixed.get("subject") or subj,
                    fixed["body"],
                    company_name=company_name,
                    sender_name=eff_sender,
                    mode=eff_mode,
                    preserve_subject_case=preserve_subject_case,
                )
                new_report = self.grade_email(
                    new_subj,
                    new_txt,
                    step=step,
                    company_intel=company_intel,
                    max_words_override=max_words_override,
                    preserve_subject_case=preserve_subject_case,
                    max_exclamations=max_exclamations,
                )
                if new_report["score"] >= report["score"]:
                    return new_subj, new_txt, new_report
        except Exception:
            pass

        return subj, txt, report


sales_qa_gate = SalesQAGate()
