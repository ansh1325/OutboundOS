import re
import dns.resolver
from typing import List, Dict, Any, Optional
import httpx
from bs4 import BeautifulSoup
from scrapers.crawl_engine import crawl_website

# Junk email prefixes to ignore
JUNK_PREFIXES = {
    "sentry", "wixpress", "support", "help", "privacy", "abuse", "noreply",
    "no-reply", "mailer-daemon", "webmaster", "security", "legal", "terms",
    "domain", "whois", "notification", "billing"
}

PLACEHOLDER_EMAILS = {
    'you@email.com', 'jane@email.com', 'john@email.com', 'test@test.com',
    'user@domain.com', 'info@example.com', 'contact@example.com', 'yourname@email.com'
}

BLOCKED_EMAIL_DOMAINS = {
    'email.com', 'example.com', 'domain.com', 'sentry.io', 'wixpress.com'
}

EMAIL_REGEX = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')
TITLE_NAME_REGEX = re.compile(r'\b(Dr\.|Doctor|Founder|Owner|Principal|Director|CEO|Managing Director)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)', re.IGNORECASE)

def verify_domain_mx(email: str) -> Dict[str, Any]:
    """Verifies that the target email domain has valid DNS MX records to prevent hard bounces."""
    if not email or "@" not in email:
        return {"valid": False, "reason": "Malformed email format"}
    
    domain = email.split("@")[1].strip().lower()
    try:
        answers = dns.resolver.resolve(domain, 'MX', lifetime=5.0)
        mx_hosts = [str(r.exchange).rstrip('.') for r in answers]
        return {"valid": True, "mx_hosts": mx_hosts, "primary_mx": mx_hosts[0] if mx_hosts else ""}
    except Exception as e:
        return {"valid": False, "reason": f"No MX records found for {domain}: {str(e)}"}

def extract_decision_maker_name(text: str, email: str) -> str:
    """Extracts founder/owner/doctor name from site copy or personal email prefix."""
    # 1. Check title patterns in site copy (e.g. Dr. Marcus, Founder John Smith)
    matches = TITLE_NAME_REGEX.findall(text)
    for title, name in matches:
        clean_name = f"{title.capitalize()} {name}".strip()
        if len(clean_name.split()) <= 3 and len(clean_name) < 30:
            return clean_name
            
    # 2. Derive from personal email prefix if formatted like alex@ or sarah.jenkins@
    if email and "@" in email:
        prefix = email.split("@")[0].lower()
        if prefix not in ("info", "contact", "hello", "team", "office", "admin", "sales", "support"):
            clean_prefix = re.sub(r'[^a-zA-Z.]', '', prefix)
            parts = clean_prefix.split('.')
            if parts and parts[0]:
                return parts[0].capitalize()
                
    return ""

async def extract_verified_human_lead(company_name: str, website: str) -> Dict[str, Any]:
    """
    Crawls website specifically looking for:
    1. Real decision maker emails (contact@, info@, owner@, firstname@)
    2. Names of owners/founders/directors
    3. Live DNS MX verification (Zero Bounce Guarantee)
    """
    cleaned_website = website.strip()
    if not cleaned_website.startswith("http"):
        cleaned_website = "https://" + cleaned_website

    # 1. Crawl homepage
    crawl_data = await crawl_website(cleaned_website)
    text = crawl_data.get("markdown", "") + " " + crawl_data.get("description", "")
    
    found_emails = set(EMAIL_REGEX.findall(text))
    valid_emails = []

    for email in found_emails:
        email_clean = email.strip().lower().rstrip('.,;:!?')
        prefix = email_clean.split("@")[0]
        email_dom = email_clean.split("@")[1].rstrip('.') if "@" in email_clean else ""
        # Ignore image files or invalid extensions
        if any(email_clean.endswith(ext) for ext in [".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp"]):
            continue
        if prefix in JUNK_PREFIXES or email_clean in PLACEHOLDER_EMAILS or any(ph in email_clean for ph in ['user@domain', 'info@example', 'test@test', 'you@email', 'jane@email']):
            continue
        if email_dom in BLOCKED_EMAIL_DOMAINS or any(bad in email_dom for bad in ['domain.com', 'example.com', 'email.com', 'test.com']):
            continue
        valid_emails.append(email_clean)

    # Prioritize personal human emails over generic info@
    chosen_email = ""
    for e in valid_emails:
        prefix = e.split("@")[0]
        if prefix not in ("info", "admin", "office", "contact", "support"):
            chosen_email = e
            break
            
    if not chosen_email and valid_emails:
        chosen_email = valid_emails[0]

    # If no email on homepage, check /contact or /about
    if not chosen_email:
        for sub in ['/contact', '/contact-us', '/about', '/about-us']:
            try:
                sub_url = cleaned_website.rstrip('/') + sub
                sub_data = await crawl_website(sub_url)
                sub_text = sub_data.get("markdown", "")
                sub_emails = set(EMAIL_REGEX.findall(sub_text))
                for e in sub_emails:
                    e_clean = e.strip().lower()
                    e_prefix = e_clean.split("@")[0]
                    e_dom = e_clean.split("@")[1] if "@" in e_clean else ""
                    if e_prefix not in JUNK_PREFIXES and e_clean not in PLACEHOLDER_EMAILS and e_dom not in BLOCKED_EMAIL_DOMAINS:
                        chosen_email = e_clean
                        text += " " + sub_text
                        break
                if chosen_email:
                    break
            except Exception:
                pass

    # ZERO-BOUNCE RULE: If no real email exists on the site, DISCARD. NEVER guess synthetic contact@ emails!
    if not chosen_email:
        return None

    # 2. Extract decision maker name
    decision_maker = extract_decision_maker_name(text, chosen_email)

    # 3. Live DNS MX verification to prevent bounces
    mx_check = verify_domain_mx(chosen_email)

    return {
        "company_name": company_name,
        "website": cleaned_website,
        "verified_email": chosen_email,
        "decision_maker": decision_maker,
        "mx_valid": mx_check["valid"],
        "mx_host": mx_check.get("primary_mx", ""),
        "load_seconds": crawl_data.get("load_seconds", 3.2),
        "crawl_text": text[:3000]
    }
