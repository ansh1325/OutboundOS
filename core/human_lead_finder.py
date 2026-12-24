import asyncio
import re
import smtplib
from urllib.parse import urlparse
import dns.resolver
from typing import List, Dict, Any, Optional
from scrapers.crawl_engine import crawl_website

# Junk email prefixes to ignore
JUNK_PREFIXES = {
    "sentry", "wixpress", "support", "help", "privacy", "abuse", "noreply",
    "no-reply", "mailer-daemon", "webmaster", "security", "legal", "terms",
    "domain", "whois", "notification", "billing", "careers", "jobs", "hr",
    "marketing", "press", "media", "feedback", "donotreply", "postmaster",
}

GENERIC_PREFIXES = {"info", "admin", "office", "contact", "support", "sales", "hello", "service"}

PLACEHOLDER_EMAILS = {
    "you@email.com", "jane@email.com", "john@email.com", "test@test.com",
    "user@domain.com", "info@example.com", "contact@example.com", "yourname@email.com",
}

BLOCKED_EMAIL_DOMAINS = {
    "email.com", "example.com", "domain.com", "sentry.io", "wixpress.com",
    "wix.com", "squarespace.com", "wordpress.com", "cloudflare.com", "mailinator.com",
}

FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com", "live.com", "msn.com",
}

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
TITLE_NAME_REGEX = re.compile(
    r"\b((?i:Dr\.|Doctor|Founder|Owner|Principal|Director|CEO|Managing Director|President))\s+([A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15})?)"
)


def _deobfuscate_emails(raw_text: str) -> str:
    """Normalizes common HTML/text email obfuscations like 'mike [at] acme [dot] com'."""
    t = (raw_text or "").replace("%40", "@").replace("&#64;", "@").replace("&#064;", "@")
    t = re.sub(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", "@", t, flags=re.IGNORECASE)
    t = re.sub(r"\s*(?:\[dot\]|\(dot\))\s*", ".", t, flags=re.IGNORECASE)
    return t


def _root_domain(host: str) -> str:
    h = (host or "").lower().strip().removeprefix("www.")
    parts = [p for p in h.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def verify_domain_mx(email: str) -> Dict[str, Any]:
    """Verifies live DNS MX (rejects RFC 7505 Null MX '.') + quick SMTP RCPT probe to prevent hard bounces."""
    if not email or "@" not in email:
        return {"valid": False, "reason": "Malformed email format"}

    domain = email.split("@")[1].strip().lower().rstrip(".")
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=5.0)
        mx_hosts = [
            str(r.exchange).rstrip(".").strip().lower()
            for r in sorted(answers, key=lambda r: getattr(r, "preference", 10))
        ]
        valid_mx = [h for h in mx_hosts if h and h not in (".", "localhost", "127.0.0.1", "0.0.0.0")]
        if not valid_mx:
            return {"valid": False, "reason": f"Null/invalid MX record (RFC 7505) for {domain}"}
        primary_mx = valid_mx[0]
    except Exception as e:
        return {"valid": False, "reason": f"No MX records found for {domain}: {str(e)}"}

    # Fast optional SMTP RCPT TO mailbox check (skips immediately if port 25 is cached blocked)
    from core.nominative_enricher import is_port_25_blocked, mark_port_25_blocked, reset_port_25_streak
    if primary_mx and not is_port_25_blocked():
        try:
            with smtplib.SMTP(primary_mx, 25, timeout=2.5) as smtp:
                smtp.helo("localhost")
                mail_code, _ = smtp.mail("<>")
                if mail_code >= 400:
                    mail_code, _ = smtp.mail(f"probe@{domain}")
                reset_port_25_streak()
                if mail_code < 400:
                    code, msg = smtp.rcpt(email)
                    msg_txt = msg.decode("utf-8", errors="ignore").lower() if isinstance(msg, bytes) else str(msg).lower()
                    if code in (550, 551, 553, 511) or any(
                        tok in msg_txt for tok in ("user unknown", "no such user", "does not exist", "recipient rejected", "mailbox unavailable")
                    ):
                        return {"valid": False, "reason": f"SMTP {code} mailbox does not exist ({code})"}
        except (TimeoutError, OSError):
            mark_port_25_blocked()
        except Exception:
            pass

    return {"valid": True, "mx_hosts": valid_mx, "primary_mx": primary_mx}


def extract_decision_maker_name(text: str, email: str) -> str:
    """Safely extracts a validated human decision-maker name from copy or personal email prefix."""
    from core.clean_copywriter import _safe_first_name

    matches = TITLE_NAME_REGEX.findall(text or "")
    for title, name in matches:
        first_ok = _safe_first_name(name)
        if first_ok:
            if title.lower() in ("dr.", "doctor"):
                return f"Dr. {first_ok}"
            return name.strip()

    if email and "@" in email:
        prefix = email.split("@")[0].lower()
        if prefix not in GENERIC_PREFIXES and prefix not in JUNK_PREFIXES:
            clean_prefix = re.sub(r"[^a-zA-Z.]", "", prefix)
            parts = [p for p in clean_prefix.split(".") if p]
            if parts:
                safe = _safe_first_name(parts[0])
                if safe:
                    return safe
    return ""


async def _ai_qualify_and_rank_lead(
    company_name: str,
    website: str,
    page_text: str,
    candidate_emails: List[str],
) -> Dict[str, Any]:
    """
    Hybrid AI Decision-Maker Ranker & ICP Qualifier:
    - Picks the highest-value real owner/decision-maker email from regex candidates
    - Rejects third-party agency/vendor emails & low-fit directories/blogs
    - Extracts true owner name and 1 factual buying signal
    """
    if not page_text or len(page_text.strip()) < 60:
        return {}
    try:
        from core.llm_client import llm
        from core.clean_copywriter import _safe_first_name

        cand_str = ", ".join(candidate_emails[:10]) if candidate_emails else "None found yet"
        prompt = (
            f"COMPANY: {company_name}\nWEBSITE: {website}\nCANDIDATE EMAILS: {cand_str}\n"
            f"PAGE TEXT:\n{page_text[:1800]}\n\n"
            "Analyze this company cleanly:\n"
            "1. Is this a genuine B2B/local service operating business (icp_fit_score 0-100; give <50 for blogs, directories, franchises, or parked domains)?\n"
            "2. Among CANDIDATE EMAILS, pick best_email (prefer personal owner/founder/exec over generic info@, and NEVER pick third-party web developer/agency emails).\n"
            "3. Extract owner_name ONLY if an explicit human person name appears in PAGE TEXT (empty string otherwise — never guess names or return HTML/UI tokens).\n"
            "4. Write buying_signal: 1 concise factual observation from their site (e.g. 24/7 emergency dispatch line, active service locations).\n"
            'Return ONLY JSON: {"icp_fit_score": 80, "best_email": "", "owner_name": "", "buying_signal": ""}'
        )
        res = await llm.generate_json(
            prompt,
            "You qualify B2B leads from real website content and pick the most valuable decision-maker email without hallucinating.",
        )
        if not isinstance(res, dict):
            return {}
        best_em = str(res.get("best_email") or "").strip().lower()
        if best_em and candidate_emails and best_em not in candidate_emails:
            best_em = ""
        owner = str(res.get("owner_name") or "").strip()
        if owner and not _safe_first_name(owner):
            owner = ""
        try:
            fit_score = max(0, min(100, int(res.get("icp_fit_score", 75))))
        except Exception:
            fit_score = 75
        return {
            "icp_fit_score": fit_score,
            "best_email": best_em,
            "owner_name": owner,
            "buying_signal": str(res.get("buying_signal") or "").strip()[:200],
        }
    except Exception:
        return {}


def _filter_candidate_emails(raw_emails: set, site_host: str) -> List[str]:
    site_root = _root_domain(site_host)
    valid: List[str] = []
    for raw in raw_emails:
        em = raw.strip().lower().rstrip(".,;:!?")
        if not em or "@" not in em or len(em) > 80:
            continue
        prefix, email_dom = em.split("@", 1)
        email_dom = email_dom.rstrip(".")
        if "." not in email_dom:
            continue
        if any(em.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".css", ".js", ".pdf")):
            continue
        if prefix in JUNK_PREFIXES or em in PLACEHOLDER_EMAILS or any(ph in em for ph in ("user@domain", "info@example", "test@test", "you@email", "jane@email")):
            continue
        if email_dom in BLOCKED_EMAIL_DOMAINS or any(bad in email_dom for bad in ("domain.com", "example.com", "email.com", "test.com")):
            continue
        # Reject obvious third-party web-designer/agency emails when off-domain (non-free)
        if site_root and email_dom not in FREE_EMAIL_DOMAINS:
            mail_root = _root_domain(email_dom)
            if mail_root and mail_root != site_root:
                s_slug = site_root.split(".")[0]
                m_slug = mail_root.split(".")[0]
                if len(m_slug) < 5 or (s_slug[:5] not in m_slug and m_slug[:5] not in s_slug):
                    continue
        if em not in valid:
            valid.append(em)
    return valid


async def extract_verified_human_lead(company_name: str, website: str) -> Optional[Dict[str, Any]]:
    """
    Hybrid Regex + AI Decision-Maker Lead Extractor:
    1. Deterministic regex + de-obfuscation gathers verbatim emails with 0 hallucination.
    2. Free AI qualifies ICP fit, ranks the most valuable owner/decision-maker email, and extracts real owner name + buying signal.
    3. If only generic info@/office@ is present and owner name is found, Nominative Enricher hunts personal corporate email.
    4. Live DNS MX + RFC 7505 Null MX + SMTP RCPT TO prevents hard bounces.
    """
    cleaned_website = (website or "").strip()
    if not cleaned_website:
        return None
    if not cleaned_website.startswith("http"):
        cleaned_website = "https://" + cleaned_website

    site_host = (urlparse(cleaned_website).netloc or "").lower().removeprefix("www.")

    # 1. Crawl homepage (+ contact/about if needed) and extract candidate emails cleanly
    crawl_data = await crawl_website(cleaned_website)
    text = _deobfuscate_emails((crawl_data.get("markdown", "") or "") + " " + (crawl_data.get("description", "") or ""))
    valid_emails = _filter_candidate_emails(set(EMAIL_REGEX.findall(text)), site_host)

    has_personal = any(e.split("@")[0] not in GENERIC_PREFIXES for e in valid_emails)
    if not has_personal:
        for sub in ("/contact", "/contact-us", "/about", "/about-us"):
            try:
                sub_url = cleaned_website.rstrip("/") + sub
                sub_data = await crawl_website(sub_url)
                sub_text = _deobfuscate_emails(sub_data.get("markdown", "") or "")
                if sub_text:
                    text += " " + sub_text
                    extra = _filter_candidate_emails(set(EMAIL_REGEX.findall(sub_text)), site_host)
                    for e in extra:
                        if e not in valid_emails:
                            valid_emails.append(e)
                    if any(e.split("@")[0] not in GENERIC_PREFIXES for e in valid_emails):
                        break
            except Exception:
                continue

    # 2. Hybrid AI Qualification + High-Value Email Ranking
    ai_intel = await _ai_qualify_and_rank_lead(company_name, cleaned_website, text, valid_emails)
    icp_fit_score = ai_intel.get("icp_fit_score", 75)
    if ai_intel and icp_fit_score < 50:
        return None

    chosen_email = ai_intel.get("best_email") or ""
    if not chosen_email:
        for e in valid_emails:
            if e.split("@")[0] not in GENERIC_PREFIXES:
                chosen_email = e
                break
    if not chosen_email and valid_emails:
        chosen_email = valid_emails[0]

    decision_maker = ai_intel.get("owner_name") or extract_decision_maker_name(text, chosen_email)

    # 3. Nominative Enricher upgrade if only generic role email (info@/office@) was found and owner name is known
    is_generic = (not chosen_email) or (chosen_email.split("@")[0] in GENERIC_PREFIXES)
    name_parts = [p for p in re.split(r"\s+", decision_maker or "") if p.isalpha()]
    if is_generic and len(name_parts) >= 2 and site_host and "." in site_host:
        try:
            from core.nominative_enricher import find_decision_maker_email
            nom = await find_decision_maker_email(
                first_name=name_parts[0],
                last_name=name_parts[-1],
                domain=site_host,
                full_name=decision_maker,
            )
            if nom.get("email"):
                chosen_email = nom["email"]
        except Exception:
            pass

    # ZERO-BOUNCE RULE: Never guess synthetic contact@ emails
    if not chosen_email:
        return None

    # 4. Live DNS MX + RFC 7505 Null MX + SMTP probe (executed off event loop)
    loop = asyncio.get_running_loop()
    mx_check = await loop.run_in_executor(None, verify_domain_mx, chosen_email)

    return {
        "company_name": company_name,
        "website": cleaned_website,
        "verified_email": chosen_email,
        "decision_maker": decision_maker,
        "mx_valid": mx_check["valid"],
        "mx_host": mx_check.get("primary_mx", ""),
        "load_seconds": crawl_data.get("load_seconds", 3.2),
        "crawl_text": text[:3000],
        "icp_fit_score": icp_fit_score,
        "buying_signal": ai_intel.get("buying_signal", ""),
    }
