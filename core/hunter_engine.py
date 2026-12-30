import asyncio
import html
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import dns.resolver
import httpx

from core.nominative_enricher import (
    generate_email_candidates,
    get_primary_mx_host,
    _probe_smtp_candidates,
)

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
OBFUSCATED_AT_RE = re.compile(
    r"(?<![a-zA-Z0-9._%+\-])([a-zA-Z0-9._%+\-]{2,40})"
    r"(?:\s*(?:\[at\]|\(at\)|\{at\})\s*)"
    r"([a-zA-Z0-9\-]{1,63}(?:(?:\.| ?\[dot\] ?| ?\(dot\) ?)[a-zA-Z0-9\-]{1,63}){0,3}"
    r"(?:\.| ?\[dot\] ?| ?\(dot\) ?)[a-zA-Z]{2,8})\b",
    re.IGNORECASE,
)


def normalize_domain(domain_or_url: str) -> str:
    raw = (domain_or_url or "").strip().lower()
    raw = re.sub(r"^https?://", "", raw)
    raw = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in raw:
        raw = raw.split("@", 1)[1]
    if raw.startswith("www."):
        raw = raw[4:]
    return raw.strip(".")


def decode_cf_email(hex_str: str) -> str:
    """Decodes Cloudflare data-cfemail XOR obfuscation."""
    try:
        clean = (hex_str or "").strip()
        if len(clean) < 4:
            return ""
        r = int(clean[:2], 16)
        chars = [chr(int(clean[i:i + 2], 16) ^ r) for i in range(2, len(clean), 2)]
        decoded = "".join(chars).strip().lower()
        return decoded if "@" in decoded else ""
    except Exception:
        return ""


def extract_emails_from_html(
    html_text: str,
    domain_filter: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> List[str]:
    """Extracts clean real emails from HTML, mailto links, Cloudflare XOR tokens, and [at]/[dot] obfuscation."""
    if not html_text:
        return []
    from core.lead_replenisher import is_clean_lead_email

    unescaped = html.unescape(html_text)
    found: List[str] = []

    for cf_hex in re.findall(r'data-cfemail=["\']([0-9a-fA-F]{6,})["\']', unescaped):
        dec = decode_cf_email(cf_hex)
        if dec:
            found.append(dec)

    for mt in re.findall(r'mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})', unescaped, re.IGNORECASE):
        found.append(mt.lower().strip())

    # Strip <script>, <style>, and HTML comments before body regex so CSS font/plugin author emails never leak in
    visible_html = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>|<!--.*?-->", " ", unescaped, flags=re.IGNORECASE | re.DOTALL)
    for raw_em in EMAIL_REGEX.findall(visible_html):
        found.append(raw_em.lower().strip())

    # Collapse whitespace before scanning obfuscated [at]/[dot] patterns to guarantee linear-time matching
    plain_visible = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", visible_html))[:350_000]
    for local_p, dom_p in OBFUSCATED_AT_RE.findall(plain_visible):
        clean_dom = re.sub(r"\s*(?:\[dot\]|\(dot\))\s*", ".", dom_p, flags=re.IGNORECASE).replace(" ", "")
        found.append(f"{local_p.strip()}@{clean_dom}".lower())

    dom_norm = normalize_domain(domain_filter)
    deduped: List[str] = []
    seen: Set[str] = set()
    for em in found:
        em_clean = em.strip(".,;:!?\"'()<>").lower()
        if em_clean in seen:
            continue
        if is_clean_lead_email(
            em_clean,
            website_domain=dom_norm,
            allow_career_roles=allow_career_roles,
            allow_global_tlds=allow_global_tlds,
            is_restoration=is_restoration,
        ):
            seen.add(em_clean)
            deduped.append(em_clean)
    return deduped


def _classify_mx_provider(mx_host: str) -> str:
    h = (mx_host or "").lower()
    if "google" in h or "gmail" in h or "aspmx.l.google" in h:
        return "Google Workspace"
    if "outlook" in h or "protection.outlook" in h:
        return "Microsoft 365"
    if "zoho" in h:
        return "Zoho Mail"
    if "secureserver" in h:
        return "GoDaddy"
    if "mimecast" in h or "pphosted" in h or "ppe-hosted" in h or "proofpoint" in h or "barracuda" in h:
        return "Enterprise Gateway"
    if "hostinger" in h or "titan" in h or "privateemail" in h:
        return "Hostinger / Namecheap"
    return mx_host or "Custom SMTP"


def inspect_domain_dns(domain_or_url: str) -> Dict[str, Any]:
    """Queries live DNS MX, SPF, and DMARC records to measure domain deliverability health."""
    domain = normalize_domain(domain_or_url)
    res: Dict[str, Any] = {
        "domain": domain,
        "mx_valid": False,
        "mx_host": None,
        "provider": "None",
        "has_spf": False,
        "has_dmarc": False,
        "self_hosted_mx": False,
        "forwarding_mx": False,
    }
    if not domain or "." not in domain:
        return res

    mx_host = get_primary_mx_host(domain)
    if not mx_host:
        return res

    if re.search(
        r"(?:^|\.)(?:park(?:ed|ing)?|sedoparking|bodis|expired|nullmx)(?:[.-]|$)|(?:^|\.)above\.com$",
        mx_host.lower(),
    ):
        return res

    mx_low = mx_host.lower()
    res["mx_valid"] = True
    res["mx_host"] = mx_host
    res["provider"] = _classify_mx_provider(mx_host)
    res["self_hosted_mx"] = (mx_low == domain or mx_low == f"mail.{domain}" or mx_low == f"smtp.{domain}")
    res["forwarding_mx"] = any(tok in mx_low for tok in ("registrar-servers.com", "forwardemail.net", "improvmx.com"))

    try:
        txt_answers = dns.resolver.resolve(domain, "TXT", lifetime=2.0)
        for rdata in txt_answers:
            txt_val = str(rdata).lower()
            if "v=spf1" in txt_val:
                res["has_spf"] = True
                break
    except Exception:
        pass

    try:
        dmarc_answers = dns.resolver.resolve(f"_dmarc.{domain}", "TXT", lifetime=2.0)
        for rdata in dmarc_answers:
            if "v=dmarc1" in str(rdata).lower():
                res["has_dmarc"] = True
                break
    except Exception:
        pass

    return res


def infer_domain_pattern(emails: List[str], domain: str) -> str:
    """Infers dominant personal naming format on a company domain from observed emails."""
    dom = normalize_domain(domain)
    generic = {"info", "contact", "office", "support", "admin", "sales", "service", "hello", "team", "dispatch", "quotes", "help"}
    counts: Dict[str, int] = {}
    for em in emails or []:
        if "@" not in em:
            continue
        local, edom = em.lower().split("@", 1)
        if normalize_domain(edom) != dom or local in generic:
            continue
        if "." in local:
            parts = local.split(".")
            pat = "{f}.{last}" if len(parts[0]) == 1 else "{first}.{last}"
        elif "_" in local:
            pat = "{first}_{last}"
        elif re.match(r"^[a-z]{4,14}$", local):
            pat = "{first}"
        else:
            pat = "{f}{last}"
        counts[pat] = counts.get(pat, 0) + 1
    if not counts:
        return "{first}@" + dom if dom else ""
    best = max(counts.items(), key=lambda kv: kv[1])[0]
    return f"{best}@{dom}"


def score_email_confidence(
    email: str,
    domain_dns: Dict[str, Any],
    on_site: bool = False,
    smtp_state: str = "unprobed",
    matches_pattern: bool = False,
    site_domain: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> Tuple[int, str, List[str]]:
    """
    Computes an honest 0-100 deliverability confidence score & verdict:
    - verified (>= 85)
    - likely_valid (70-84)
    - mx_only (50-69)
    - risky_catch_all (catch-all MX)
    - invalid (0-25)
    """
    from core.lead_replenisher import GENERIC_ROLE_PREFIXES, is_clean_lead_email

    el = (email or "").strip().lower()
    dom = normalize_domain(site_domain or domain_dns.get("domain") or (el.split("@", 1)[1] if "@" in el else ""))
    if not el or not is_clean_lead_email(
        el,
        website_domain=dom,
        allow_career_roles=allow_career_roles,
        allow_global_tlds=allow_global_tlds,
        is_restoration=is_restoration,
    ):
        return 0, "invalid", ["Failed syntax, role, or blocked-domain guard"]

    if not domain_dns.get("mx_valid"):
        return 0, "invalid", ["No valid MX record found"]

    signals: List[str] = [f"MX: {domain_dns.get('provider', 'Valid')}"]
    if domain_dns.get("has_spf"):
        signals.append("SPF configured")
    if domain_dns.get("has_dmarc"):
        signals.append("DMARC configured")
    if on_site:
        signals.append("Found directly on company website")

    is_generic = el.startswith(GENERIC_ROLE_PREFIXES)

    if smtp_state == "smtp_verified":
        score = 94 + (2 if domain_dns.get("has_spf") else 0) + (2 if domain_dns.get("has_dmarc") else 0) + (1 if on_site else 0)
        signals.append("Live SMTP RCPT verified (250 OK)")
        return min(99, score), "verified", signals

    if smtp_state == "smtp_rejected":
        signals.append("Mail server rejected mailbox (550 user unknown)")
        return 8, "invalid", signals

    if smtp_state == "catch_all":
        score = 56 + (8 if on_site else 0) + (4 if domain_dns.get("has_spf") else 0) + (3 if domain_dns.get("has_dmarc") else 0)
        signals.append("Domain accepts catch-all addresses")
        return min(72, score), "risky_catch_all", signals

    # Strictly penalize high-bounce generic roles (empirical 46.7% contact@ bounce rate) and unauthenticated domains when unprobed via SMTP
    high_risk_roles = ("contact@", "inquiries@", "inquiry@", "admin@", "support@", "reception@", "booking@", "workorders@", "frontdesk@", "alert@", "alerts@", "schedule@", "dot@", "pressrelease@", "press@", "pr@")
    if is_generic and smtp_state != "smtp_verified":
        if el.startswith(high_risk_roles):
            if on_site and domain_dns.get("has_spf") and domain_dns.get("has_dmarc") and domain_dns.get("provider") in ("Google Workspace", "Microsoft 365"):
                signals.append("High-bounce-prefix role on authenticated Google/M365 domain (unprobed)")
                return 64, "likely_valid", signals
            signals.append("High bounce risk: unprobed role prefix (contact@/admin@/support@)")
            return 42, "risky_unverified", signals
        if on_site and domain_dns.get("mx_valid") and domain_dns.get("has_spf") and domain_dns.get("has_dmarc") and not domain_dns.get("forwarding_mx"):
            prov = domain_dns.get("provider")
            if prov in ("Google Workspace", "Enterprise Gateway"):
                signals.append("On-site generic role on SPF+DMARC Workspace/Gateway domain (unprobed)")
                return 68, "likely_valid", signals
            if prov == "Microsoft 365" and el.startswith(("contact@", "info@")) and not allow_career_roles:
                signals.append("Unprobed M365 role mailbox risk (550 5.4.1 Directory Based Edge Blocking)")
                return 48, "risky_unverified", signals
            if prov == "Microsoft 365":
                signals.append("On-site generic role on SPF+DMARC M365 domain (unprobed)")
                return 66, "likely_valid", signals
            if "Hostinger" in str(prov or ""):
                signals.append("High bounce risk: unprobed Hostinger/Namecheap generic role without SMTP confirmation")
                return 46, "risky_unverified", signals
            signals.append("On-site generic role on SPF+DMARC authenticated domain (unprobed)")
            return 66, "likely_valid", signals
        signals.append("High bounce risk: unprobed generic role without verified SMTP or SPF+DMARC auth")
        return 46, "risky_unverified", signals

    if on_site:
        score = 72 + (6 if domain_dns.get("has_spf") else 0) + (4 if domain_dns.get("has_dmarc") else 0) + (2 if not is_generic else 0)
        if smtp_state != "smtp_verified":
            if not domain_dns.get("has_spf") and not domain_dns.get("has_dmarc"):
                signals.append("Unprobed domain lacks both SPF & DMARC auth records")
                return min(62, score - 10), "risky_unverified", signals
            # Never emit 'verified' without SMTP RCPT confirmation; unprobed on-site emails cap at likely_valid
            if is_generic:
                score = min(74, score)
            else:
                score = min(84, score)
            status = "likely_valid"
        else:
            status = "verified" if score >= 85 else "likely_valid"
        return min(95, score), status, signals

    if matches_pattern:
        signals.append("Unprobed inferred pattern guess (not found on-site or SMTP-confirmed)")
        return 48, "risky_unverified", signals

    score = 54 + (6 if domain_dns.get("has_spf") else 0) + (4 if domain_dns.get("has_dmarc") else 0) - (8 if is_generic else 0)
    status = "likely_valid" if (score >= 66 and not is_generic) else ("risky_unverified" if is_generic else "mx_only")
    return max(30, min(70, score)), status, signals


def verify_email_sync(
    email: str,
    domain_dns: Optional[Dict[str, Any]] = None,
    on_site: bool = False,
    matches_pattern: bool = False,
    site_domain: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> Dict[str, Any]:
    from core.lead_replenisher import GENERIC_ROLE_PREFIXES
    el = (email or "").strip().lower()
    dom = el.split("@", 1)[1] if "@" in el else ""
    dns_info = domain_dns or inspect_domain_dns(dom)
    smtp_state = "unprobed"
    if dns_info.get("mx_valid") and dns_info.get("mx_host"):
        probe = _probe_smtp_candidates(dns_info["mx_host"], dns_info["domain"], [el])
        if probe.get("verified_email") == el:
            smtp_state = "smtp_verified"
        elif probe.get("is_catch_all"):
            smtp_state = "catch_all"
        elif el in (probe.get("rejected_emails") or []):
            smtp_state = "smtp_rejected"
    conf, status, signals = score_email_confidence(
        el,
        dns_info,
        on_site=on_site,
        smtp_state=smtp_state,
        matches_pattern=matches_pattern,
        site_domain=site_domain,
        allow_career_roles=allow_career_roles,
        allow_global_tlds=allow_global_tlds,
        is_restoration=is_restoration,
    )
    return {
        "email": el,
        "domain": dns_info.get("domain", dom),
        "confidence": conf,
        "status": status,
        "mx_valid": bool(dns_info.get("mx_valid")),
        "high_bounce_risk": (
            status in ("invalid", "risky_unverified", "mx_only")
            or (status == "risky_catch_all" and ((not on_site) or el.startswith(GENERIC_ROLE_PREFIXES) or conf < 72))
        ),
        "provider": dns_info.get("provider", "None"),
        "has_spf": bool(dns_info.get("has_spf")),
        "has_dmarc": bool(dns_info.get("has_dmarc")),
        "signals": signals,
    }


async def verify_email(
    email: str,
    website_domain: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> Dict[str, Any]:
    """Async Hunter-style single email verification returning confidence score & deliverability signals."""
    el = (email or "").strip().lower()
    loop = asyncio.get_running_loop()
    dns_dom = el.split("@", 1)[1] if "@" in el else normalize_domain(website_domain)
    dns_info = await loop.run_in_executor(None, inspect_domain_dns, dns_dom)
    return await loop.run_in_executor(
        None,
        lambda: verify_email_sync(
            el,
            dns_info,
            False,
            False,
            website_domain,
            allow_career_roles=allow_career_roles,
            allow_global_tlds=allow_global_tlds,
            is_restoration=is_restoration,
        ),
    )


async def search_domain(
    domain_or_url: str,
    full_name: str = "",
    *,
    allow_career_roles: bool = False,
    allow_global_tlds: bool = False,
    is_restoration: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Hunter.io-equivalent async domain finder:
    Crawls homepage/contact/about/team pages, decodes obfuscated emails, inspects MX/SPF/DMARC,
    infers the corporate naming pattern, probes SMTP when reachable, and ranks verified addresses.
    """
    domain = normalize_domain(domain_or_url)
    if not domain or "." not in domain:
        return {
            "domain": domain,
            "pattern": "",
            "mx_valid": False,
            "provider": "Invalid Domain",
            "has_spf": False,
            "has_dmarc": False,
            "emails": [],
            "recommended_email": None,
            "total_found": 0,
        }

    loop = asyncio.get_running_loop()
    dns_task = loop.run_in_executor(None, inspect_domain_dns, domain)

    paths = ("", "/contact", "/contact-us", "/about", "/about-us", "/team")
    candidate_bases = (f"https://{domain}", f"https://www.{domain}", f"http://{domain}")
    site_emails_ordered: List[str] = []
    discovered_names: List[str] = []

    async def _fetch_page(client: httpx.AsyncClient, path: str, base_url: str) -> str:
        try:
            r = await client.get(base_url + path)
            if r.status_code < 400 and r.text:
                return r.text
        except Exception:
            pass
        return ""

    async with httpx.AsyncClient(
        timeout=4.5,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"},
    ) as client:
        active_base = candidate_bases[0]
        home_html = ""
        for cand_base in candidate_bases:
            home_html = await _fetch_page(client, "", cand_base)
            if home_html:
                active_base = cand_base
                break
        sub_pages = await asyncio.gather(*(_fetch_page(client, p, active_base) for p in paths[1:]))
        pages = [home_html, *sub_pages]

    dns_info = await dns_task
    from core.lead_replenisher import _extract_json_ld_details
    from core.clean_copywriter import _safe_first_name

    seen_em: Set[str] = set()

    def _parse_fetched_pages():
        emails_acc: List[str] = []
        names_acc: List[str] = []
        seen_local: Set[str] = set()
        for page_html in pages:
            if not page_html:
                continue
            for em in extract_emails_from_html(
                page_html,
                domain_filter=domain,
                allow_career_roles=allow_career_roles,
                allow_global_tlds=allow_global_tlds,
                is_restoration=is_restoration,
            ):
                if em not in seen_local:
                    seen_local.add(em)
                    emails_acc.append(em)
            jld = _extract_json_ld_details(page_html)
            if jld.get("founder") and _safe_first_name(jld["founder"]):
                names_acc.append(jld["founder"])
        return emails_acc, names_acc, seen_local

    site_emails_ordered, discovered_names, seen_em = await loop.run_in_executor(None, _parse_fetched_pages)

    # Rescue JS-rendered SPAs or blocked static pages via BloodBrowser
    if not site_emails_ordered:
        try:
            from core.blood_browser import blood_browser, find_blood_browser_binary
            if find_blood_browser_binary():
                bb_pages = await asyncio.wait_for(
                    blood_browser.batch_fetch_html([f"{active_base}{p}" for p in paths[:4]], concurrency=4, timeout_ms=14000),
                    timeout=18.0,
                )
                if bb_pages:
                    pages.extend(bb_pages)
                    site_emails_ordered, discovered_names, seen_em = await loop.run_in_executor(None, _parse_fetched_pages)
        except Exception:
            pass

    target_name = (full_name or (discovered_names[0] if discovered_names else "")).strip()
    pattern = infer_domain_pattern(site_emails_ordered, domain)

    pattern_candidates: List[str] = []
    name_parts = [p for p in re.split(r"\s+", target_name) if p.isalpha()]
    if len(name_parts) >= 2:
        pattern_candidates = generate_email_candidates(name_parts[0], name_parts[-1], domain)

    # Probe SMTP candidates in batch once if MX reachable
    smtp_results: Dict[str, str] = {}
    if dns_info.get("mx_valid") and dns_info.get("mx_host"):
        probe_pool = list(dict.fromkeys(site_emails_ordered[:6] + pattern_candidates[:6]))
        if probe_pool:
            probe = await loop.run_in_executor(None, _probe_smtp_candidates, dns_info["mx_host"], domain, probe_pool)
            if probe.get("is_catch_all"):
                for c in probe_pool:
                    smtp_results[c] = "catch_all"
            else:
                for ve in (probe.get("verified_emails") or []):
                    smtp_results[ve] = "smtp_verified"
                if probe.get("verified_email"):
                    smtp_results[probe["verified_email"]] = "smtp_verified"
                for rej in (probe.get("rejected_emails") or []):
                    smtp_results[rej] = "smtp_rejected"

    scored_entries: List[Dict[str, Any]] = []
    all_candidates = list(dict.fromkeys(site_emails_ordered + pattern_candidates[:4]))
    from core.lead_replenisher import GENERIC_ROLE_PREFIXES

    for em in all_candidates:
        on_site = em in seen_em
        is_pat = (em in pattern_candidates) and not on_site
        smtp_st = smtp_results.get(em, "unprobed")
        conf, status, signals = score_email_confidence(
            em,
            dns_info,
            on_site=on_site,
            smtp_state=smtp_st,
            matches_pattern=is_pat,
            allow_career_roles=allow_career_roles,
            allow_global_tlds=allow_global_tlds,
            is_restoration=is_restoration,
        )
        if status == "invalid":
            continue
        is_personal = not em.startswith(GENERIC_ROLE_PREFIXES)
        scored_entries.append({
            "email": em,
            "type": "personal" if is_personal else "generic",
            "source": "website" if on_site else "pattern",
            "confidence": conf,
            "status": status,
            "signals": signals,
        })

    scored_entries.sort(
        key=lambda x: (
            1 if x["status"] == "verified" else (0.5 if x["status"] == "likely_valid" else 0),
            1 if x["type"] == "personal" else 0,
            x["confidence"],
        ),
        reverse=True,
    )

    rec = scored_entries[0]["email"] if scored_entries else None
    return {
        "domain": domain,
        "pattern": pattern,
        "owner_detected": target_name,
        "mx_valid": bool(dns_info.get("mx_valid")),
        "mx_host": dns_info.get("mx_host"),
        "provider": dns_info.get("provider", "None"),
        "has_spf": bool(dns_info.get("has_spf")),
        "has_dmarc": bool(dns_info.get("has_dmarc")),
        "emails": scored_entries,
        "recommended_email": rec,
        "recommended_confidence": scored_entries[0]["confidence"] if scored_entries else 0,
        "recommended_status": scored_entries[0]["status"] if scored_entries else "invalid",
        "total_found": len(scored_entries),
    }
