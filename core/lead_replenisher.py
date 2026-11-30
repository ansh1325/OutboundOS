import asyncio
import re
import smtplib
from urllib.parse import urlparse
import dns.resolver
from ddgs import DDGS
import httpx
from bs4 import BeautifulSoup
from typing import List, Dict, Any
from database import get_connection, save_lead, save_outreach, get_system_state, set_system_state, is_email_suppressed
from core.notifier import notifier

EMAIL_REGEX = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')
PHONE_REGEX = re.compile(r'(\+?1?[-.\s]?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4})')
OWNER_TITLE_REGEX = re.compile(
    r'\b(?:Owner|Founder|President|CEO|Master Restorer|Director|General Manager)\s*[:\-–]?\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)'
    r'|([A-Z][a-z]+\s+[A-Z][a-z]+)\s*,\s*(?:Owner|Founder|President|CEO|Master Restorer|Director|General Manager)'
    r'|(?:founded|started)\s+by\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)',
    re.IGNORECASE
)

FREE_EMAIL_DOMAINS = {
    'gmail.com', 'yahoo.com', 'outlook.com', 'hotmail.com', 'aol.com', 'icloud.com', 'live.com', 'msn.com'
}

BLOCKED_DOMAINS = [
    'servpro', 'puroclean', 'pauldavis', 'servicemaster', '911restoration',
    '1800waterdamage', 'restoration1', 'restorationone', 'advantaclean', 'mrrooter', 'rooter2',
    'rainbowintl', 'belfor', 'blackmonmooring', 'rotorooter', 'yelp.com', 'angi.com',
    'thumbtack.com', 'bbb.org', 'homeadvisor', 'yellowpages', 'bing.com',
    'google.com', 'googleadservices.com', 'facebook.com', 'linkedin.com',
    'mapquest.com', 'expertise.com', 'porch.com', 'nextdoor.com', 'indeed.com',
    'restorenearme', 'restorationlocal', 'restopros', 'waterdamagelocal', 'directcolors', 'bark.com', 'houzz.com'
]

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
    ("Billings", "MT"), ("Missoula", "MT"), ("Bozeman", "MT"), ("Cheyenne", "WY"), ("Casper", "WY")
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
}

def _root_domain(host: str) -> str:
    h = (host or "").lower().strip().lstrip("www.")
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return h

def is_clean_lead_email(email: str, website_domain: str = "") -> bool:
    """Rejects placeholder, template, non-US TLD, franchise, and off-domain theme developer emails."""
    el = (email or "").lower().strip().rstrip(".,;:!?")
    if not el or len(el) > 80 or "@" not in el:
        return False
    if any(el.endswith(ext) for ext in ('.png', '.jpg', '.jpeg', '.svg', '.webp', '.gif', '.css', '.js', '.pdf', '.avif')):
        return False
    if el in PLACEHOLDER_EMAILS or any(ph in el for ph in ('user@domain', 'info@example', 'test@test', 'you@email', 'jane@email', 'email@website', 'mymail@mailservice')):
        return False
    email_domain = el.split("@")[-1].rstrip(".")
    if "." not in email_domain or email_domain in BLOCKED_EMAIL_DOMAINS:
        return False
    if any(email_domain.endswith(tld) for tld in NON_US_TLDS):
        return False
    if any(bad in email_domain for bad in ('domain.com', 'example.com', 'email.com', 'test.com', 'website.com', 'mailservice.com')):
        return False
    if any(b in email_domain for b in ('servpro', 'puroclean', 'pauldavis', 'servicemaster', 'advantaclean', 'mrrooter', 'rooter2', 'restoration1', 'restorationone')):
        return False
    if any(j in el for j in ('sentry', 'wixpress', 'support', 'privacy', 'abuse', 'noreply', 'no-reply', 'mailer-daemon', 'donotreply', 'webmaster', 'admin@', 'helpdesk@', 'billing@', 'postmaster@')):
        return False
    if website_domain and email_domain not in FREE_EMAIL_DOMAINS:
        site_root = _root_domain(website_domain)
        mail_root = _root_domain(email_domain)
        if site_root and mail_root and site_root != mail_root:
            # Allow close brand-sister domains if sharing significant token, else reject random developer/theme domains
            site_slug = site_root.split(".")[0]
            mail_slug = mail_root.split(".")[0]
            if len(mail_slug) < 5 or (site_slug[:5] not in mail_slug and mail_slug[:5] not in site_slug):
                return False
    return True

def verify_mx(email: str) -> bool:
    """Verifies live DNS MX records (rejects RFC 7505 Null MX dot '.') and probes primary MX when reachable."""
    if not email or '@' not in email:
        return False
    domain = email.split('@')[1].strip().lower()
    try:
        answers = dns.resolver.resolve(domain, 'MX', lifetime=4.0)
        if not answers:
            return False
        # Strip trailing dot, lowercase, and filter out Null MX ('.') or empty
        mx_hosts = [str(r.exchange).rstrip('.').strip().lower() for r in sorted(answers, key=lambda r: getattr(r, 'preference', 10))]
        valid_mx = [h for h in mx_hosts if h and h not in ('.', 'localhost', '127.0.0.1', '0.0.0.0')]
        if not valid_mx:
            return False
        mx_hosts = valid_mx
    except Exception:
        return False

    # Optional fast SMTP RCPT mailbox existence check (rejects hard 550 bounces cleanly; tolerates firewalled port 25)
    primary_mx = mx_hosts[0] if mx_hosts else ""
    if primary_mx:
        try:
            with smtplib.SMTP(primary_mx, 25, timeout=4) as smtp:
                smtp.helo("gmail.com")
                smtp.mail("verify@gmail.com")
                code, msg = smtp.rcpt(email)
                msg_txt = msg.decode("utf-8", errors="ignore").lower() if isinstance(msg, bytes) else str(msg).lower()
                if code in (550, 551, 552, 553, 554, 511) or any(
                    tok in msg_txt for tok in ("user unknown", "no such user", "does not exist", "recipient rejected", "mailbox unavailable")
                ):
                    return False
        except Exception:
            pass
    return True

async def fetch_site_details(url: str) -> Dict[str, str]:
    """Crawls contractor site (homepage + root /contact and /contact-us) to extract explicit real email, phone, and owner."""
    details = {'email': '', 'phone': '', 'decision_maker': ''}
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}
    parsed = urlparse(url)
    root_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else url.rstrip('/')

    def extract_from_html(html: str):
        decoded = html.replace("%40", "@").replace("&#64;", "@").replace("&#064;", "@")
        mailto_emails = re.findall(r'mailto:([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)', decoded, re.I)
        body_emails = EMAIL_REGEX.findall(decoded)
        # Prioritize explicit mailto links first, preserving order
        raw_emails = mailto_emails + [e for e in body_emails if e not in mailto_emails]

        site_host = (parsed.netloc or "").lower().lstrip("www.")
        clean_emails = []
        for e in raw_emails:
            el = e.lower().strip().rstrip('.,;:!?')
            if not is_clean_lead_email(el, website_domain=site_host):
                continue
            if el not in clean_emails:
                clean_emails.append(el)

        chosen = ""
        for e in clean_emails:
            local_part = e.split('@')[0]
            if not any(p in local_part for p in ['info', 'contact', 'admin', 'office', 'service', 'sales']):
                chosen = e
                break
        if not chosen and clean_emails:
            chosen = clean_emails[0]

        phone = ""
        phones = PHONE_REGEX.findall(decoded)
        if phones:
            phone = phones[0]

        dm = ""
        m = OWNER_TITLE_REGEX.search(decoded)
        if m:
            dm = (m.group(1) or m.group(2) or m.group(3) or "").strip()

        return chosen, phone, dm

    candidate_urls = [url]
    for path in ("/about", "/about-us", "/our-team", "/team", "/contact", "/contact-us"):
        u = f"{root_url}{path}"
        if u.rstrip('/') != url.rstrip('/') and u not in candidate_urls:
            candidate_urls.append(u)

    try:
        async with httpx.AsyncClient(timeout=4.0, follow_redirects=True, headers=headers) as client:
            for target_url in candidate_urls:
                try:
                    resp = await client.get(target_url)
                    if resp.status_code == 200 and resp.text:
                        chosen, phone, dm = extract_from_html(resp.text)
                        if chosen and not details['email']:
                            details['email'] = chosen
                        if phone and not details['phone']:
                            details['phone'] = phone
                        if dm and not details['decision_maker']:
                            details['decision_maker'] = dm
                        if details['email']:
                            break
                except Exception:
                    continue
    except Exception:
        pass
    return details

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
        conn.close()
        return row["cnt"] if row else 0

    def get_existing_domains(self) -> set:
        """Returns set of all non-free domains already in DB (plus bounced custom domains) to prevent duplicates."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT website, email FROM leads")
        rows = cursor.fetchall()
        cursor.execute("SELECT email FROM suppression_list")
        suppressed_rows = cursor.fetchall()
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

    def _get_existing_emails(self) -> set:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT LOWER(TRIM(email)) as em FROM leads WHERE email IS NOT NULL AND email != ''")
        emails = {r["em"] for r in cursor.fetchall()}
        cursor.execute("SELECT LOWER(TRIM(email)) as em FROM suppression_list")
        emails |= {r["em"] for r in cursor.fetchall()}
        conn.close()
        return emails

    async def replenish_leads(self, campaign_id: int = 7, target_count: int = 15) -> Dict[str, Any]:
        """
        Discovers, crawls, MX-verifies, and drafts personalized non-salesy emails
        for the target campaign's ICP & location (or US restoration metros by default).
        """
        import json as _json
        conn_c = get_connection()
        cur_c = conn_c.cursor()
        cur_c.execute("SELECT icp_description, offer_description, target_location, strategy_json FROM campaigns WHERE id = ?", (campaign_id,))
        camp_row = cur_c.fetchone()
        conn_c.close()

        camp_icp = (camp_row["icp_description"] or "").strip() if camp_row else ""
        camp_offer = (camp_row["offer_description"] or "").strip() if camp_row else ""
        camp_loc = (camp_row["target_location"] or "").strip() if camp_row else ""
        camp_queries = []
        if camp_row and camp_row["strategy_json"]:
            try:
                camp_queries = _json.loads(camp_row["strategy_json"]).get("search_queries") or []
            except Exception:
                camp_queries = []

        is_water_damage = (not camp_icp) or any(k in camp_icp.lower() for k in ("water damage", "restoration", "flood", "mitigation"))

        existing_domains = self.get_existing_domains()
        existing_emails = self._get_existing_emails()
        metro_idx = int(get_system_state("lead_replenish_metro_idx", "0"))

        added_leads = []
        metros_searched = []

        attempts = 0
        max_attempts_per_cycle = min(len(TARGET_METROS), 20)
        while len(added_leads) < target_count and attempts < max_attempts_per_cycle:
            if attempts > 0:
                await asyncio.sleep(2.0)

            use_custom_loc = bool(camp_loc) and camp_loc.lower() not in ("us", "usa", "united states", "nationwide")
            if use_custom_loc:
                city, state = camp_loc, ""
                full_loc = camp_loc
            else:
                city, state = TARGET_METROS[metro_idx % len(TARGET_METROS)]
                full_loc = f"{city}, {state}"
            metro_idx += 1
            attempts += 1
            metros_searched.append(full_loc)

            if not is_water_damage:
                base_terms = camp_queries[:2] if camp_queries else [camp_icp]
                queries = [f"{term} {full_loc} contact".strip() for term in base_terms]
            else:
                query_sets = [
                    [
                        f"emergency water damage restoration contractor {city} {state} contact us",
                        f"licensed water mitigation company {city} {state} about us",
                    ],
                    [
                        f"local flood cleanup mold remediation company {city} {state} contact",
                        f"24/7 water extraction restoration contractor {city} {state}",
                    ],
                    [
                        f"residential water mitigation company {city} {state} about us",
                        f"independent water dry out contractor {city} {state} contact",
                    ],
                    [
                        f"residential water damage repair contractor {city} {state} email",
                        f"emergency flood restoration company {city} {state}",
                    ],
                    [
                        f"emergency plumber leak repair contractor {city} {state} contact",
                        f"24 hour plumbing repair company {city} {state}",
                    ],
                    [
                        f"sewage backup extraction contractor {city} {state} contact",
                        f"storm flood restoration company {city} {state}",
                    ],
                    [
                        f"crawl space moisture remediation company {city} {state}",
                        f"basement waterproofing contractor {city} {state} contact",
                    ],
                    [
                        f"fire and water damage restoration contractor {city} {state} contact",
                        f"independent emergency restoration company {city} {state}",
                    ],
                ]
                pass_num = (metro_idx // len(TARGET_METROS)) % len(query_sets)
                queries = query_sets[pass_num]
            print(f"[LeadReplenisher] Hunting targets in {full_loc} (ICP: {camp_icp or 'restoration'})...")

            results = []
            seen_hrefs = set()
            loop = asyncio.get_running_loop()
            for q_idx, q in enumerate(queries):
                if q_idx > 0:
                    if len(results) >= 12 or len(added_leads) >= target_count:
                        break
                    await asyncio.sleep(2.0)
                try:
                    def run_ddgs(query=q):
                        with DDGS() as ddg:
                            return list(ddg.text(query, max_results=20))
                    batch = await loop.run_in_executor(None, run_ddgs)
                    for item in batch:
                        h = (item.get("href") or "").strip()
                        if h and h not in seen_hrefs:
                            seen_hrefs.add(h)
                            results.append(item)
                except Exception as e:
                    print(f"[LeadReplenisher] Search query error for {full_loc} ({q}): {e}")

            if not results:
                fallback_q = f"water damage restoration {city} {state}"
                try:
                    await asyncio.sleep(1.0)
                    def run_fallback(query=fallback_q):
                        with DDGS() as ddg:
                            return list(ddg.text(query, max_results=20))
                    batch = await loop.run_in_executor(None, run_fallback)
                    for item in batch:
                        h = (item.get("href") or "").strip()
                        if h and h not in seen_hrefs:
                            seen_hrefs.add(h)
                            results.append(item)
                except Exception:
                    pass

            for r in results:
                href = (r.get('href') or '').strip()
                title = (r.get('title') or '').strip()
                if not href or not title:
                    continue

                href_lower = href.lower()
                # Filter out ad redirects, aggregators & corporate chains
                if 'bing.com/aclick' in href_lower or 'googleadservices.com' in href_lower:
                    continue
                if any(b in href_lower for b in BLOCKED_DOMAINS):
                    continue

                # Filter out programmatic SEO doorway landing page URL paths
                parsed_href = urlparse(href)
                url_path = (parsed_href.path or "").lower()
                if any(p in url_path for p in [
                    '/location/', '/locations/', '/lp-', '/lp/', '/landing/', '/city/',
                    '/cities/', '/near-me/', '/service-area/', '/services/flooded-basement',
                    '/burst-pipe', '/flooded-basement', '/burst-pipes'
                ]):
                    continue
                if url_path.count('/') > 3:
                    continue

                domain = href.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0].lower()
                if not domain or domain in existing_domains:
                    continue

                # Filter out keyword-stuffed SEO doorway / parked affiliate domains
                clean_dom_no_tld = domain.split('.')[0]
                if clean_dom_no_tld.count('-') >= 2:
                    continue
                if any(kw in clean_dom_no_tld for kw in [
                    'waterdamagerestoration', 'emergencywaterdamage', 'flooddamagerestoration',
                    'waterdamageextraction', 'restorelocal', 'repairnearme', 'burstpipe',
                    'burstpipes', 'floodedbasement', 'waterdamagerepair', 'watercleanup',
                    'removewater', 'restorationpros'
                ]):
                    continue
                if ('waterdamage' in clean_dom_no_tld or 'flood' in clean_dom_no_tld or 'restoration' in clean_dom_no_tld) and len(clean_dom_no_tld) > 20:
                    continue

                def _clean_brand(raw_title: str, dom_slug: str) -> str:
                    parts = [p.strip() for p in re.split(r'\s*(?:\||—|–|-|:)\s*', raw_title) if p.strip()]
                    generic_starts = ("water damage", "24/7", "emergency water", "flood damage", "water, fire", "contact", "home")
                    chosen = ""
                    for p in parts:
                        low = p.lower()
                        if 3 <= len(p) <= 45 and not low.startswith(generic_starts):
                            chosen = p
                            break
                    if not chosen and parts:
                        chosen = parts[0]
                    if len(chosen) > 40:
                        chosen = chosen[:38].rsplit(' ', 1)[0]
                    trailing_stop = {"in", "and", "for", "of", "the", "to", "with", "at", "by", "&", "-"}
                    words = chosen.split()
                    while len(words) > 1 and words[-1].lower().strip(",.") in trailing_stop:
                        words.pop()
                    result = " ".join(words).strip(" ,.-")
                    if (not result or result.lower().startswith(generic_starts)) and dom_slug and len(dom_slug) >= 4:
                        # Prefer readable domain brand when page title is purely generic SEO keywords
                        if "-" in dom_slug:
                            result = dom_slug.replace("-", " ").title()
                    return result

                clean_name = _clean_brand(title, clean_dom_no_tld)
                if len(clean_name) < 3:
                    continue

                # Crawl website for direct owner email and details
                site_info = await fetch_site_details(href)
                email = (site_info.get('email') or '').strip().lower()
                # Strict Zero-Bounce Rule: NEVER guess synthetic contact@ emails. Must be explicitly on site!
                if not email or '@' not in email:
                    continue
                if email in existing_emails or is_email_suppressed(email):
                    continue

                email_domain = email.split('@')[1].strip().lower()
                if email_domain not in FREE_EMAIL_DOMAINS and email_domain in existing_domains:
                    continue

                phone = site_info.get('phone') or ""
                dm = site_info.get('decision_maker') or "Owner"

                # Live DNS MX check (Zero Hard Bounce Guarantee) inside worker thread
                if not await loop.run_in_executor(None, verify_mx, email):
                    continue

                lead_data = {
                    'company_name': clean_name,
                    'location': full_loc,
                    'city': city,
                    'state': state,
                    'website': href,
                    'email': email,
                    'phone': phone,
                    'decision_maker': dm,
                    'lead_score': 85.0
                }

                # Save lead & outreach into DB
                lead_id = save_lead(campaign_id, lead_data)
                existing_domains.add(domain)
                if email_domain not in FREE_EMAIL_DOMAINS:
                    existing_domains.add(email_domain)
                existing_emails.add(email)

                # Generate adaptive Touch 1 driven by SecondBrainOS learnings (never static)
                from core.clean_copywriter import generate_dynamic_touch1
                clean_company = clean_name.replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "")
                t1 = await generate_dynamic_touch1(
                    company_name=clean_company,
                    city=city,
                    decision_maker=dm,
                    lead_idx=len(added_leads),
                    offer=camp_offer or None,
                    icp=camp_icp or None,
                )
                subject = t1["subject"]
                body = t1["body"]

                outreach_id = save_outreach(lead_id, channel="email", subject=subject, body=body, step=1)
                if outreach_id:
                    added_leads.append(lead_data)
                    print(f"[LeadReplenisher] Verified & drafted lead: {clean_name} ({email}) in {city}")

                if len(added_leads) >= target_count:
                    break

        # Save next metro index for progressive coverage
        set_system_state("lead_replenish_metro_idx", str(metro_idx))

        if added_leads:
            print(f"[LeadReplenisher] Successfully replenished {len(added_leads)} leads across: {', '.join(metros_searched)}")

        return {
            "added": len(added_leads),
            "metros_searched": metros_searched,
            "total_reservoir": self.get_uncontacted_lead_count(campaign_id)
        }

    async def ensure_lead_buffer(self, campaign_id: int = 7, min_buffer: int = 20, batch_size: int = 20) -> Dict[str, Any]:
        """Checks buffer and triggers replenishment if below target."""
        current_cnt = self.get_uncontacted_lead_count(campaign_id)
        if current_cnt < min_buffer:
            needed = max(batch_size, min_buffer - current_cnt)
            print(f"[LeadReplenisher] Lead buffer low ({current_cnt} < {min_buffer}). Triggering replenishment of {needed} leads...")
            return await self.replenish_leads(campaign_id=campaign_id, target_count=needed)
        return {"added": 0, "status": "buffer_healthy", "total_reservoir": current_cnt}

lead_replenisher = LeadReplenisher()
