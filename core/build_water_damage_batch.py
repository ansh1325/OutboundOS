import asyncio
import re
import dns.resolver
from ddgs import DDGS
import httpx
from bs4 import BeautifulSoup
from database import save_campaign, save_lead, save_outreach, get_connection

EMAIL_REGEX = re.compile(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+')
PHONE_REGEX = re.compile(r'(\+?1?[-.\s]?\(?[0-9]{3}\)?[-.\s]?[0-9]{3}[-.\s]?[0-9]{4})')
OWNER_TITLE_REGEX = re.compile(r'\b(Owner|Founder|President|CEO|Master Restorer|Director)\s*[:\-–]?\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)', re.IGNORECASE)

BLOCKED_DOMAINS = [
    'servpro', 'puroclean', 'pauldavis', 'servicemaster', '911restoration',
    'belfor', 'blackmonmooring', 'rotorooter', 'yelp.com', 'angi.com',
    'thumbtack.com', 'bbb.org', 'homeadvisor', 'yellowpages', 'bing.com'
]

def verify_mx(email: str) -> bool:
    if not email or '@' not in email:
        return False
    domain = email.split('@')[1].strip().lower()
    try:
        answers = dns.resolver.resolve(domain, 'MX', lifetime=4.0)
        return len(answers) > 0
    except Exception:
        return False

async def fetch_site_details(url: str) -> dict:
    details = {'email': '', 'phone': '', 'decision_maker': ''}
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                html = resp.text
                # Find emails
                emails = EMAIL_REGEX.findall(html)
                clean_emails = []
                for e in emails:
                    el = e.lower()
                    if not any(el.endswith(ext) for ext in ['.png', '.jpg', '.jpeg', '.svg', '.webp']) and not any(j in el for j in ['sentry', 'wixpress', 'support', 'privacy']):
                        clean_emails.append(el)
                
                # Pick personal or primary contact
                for e in clean_emails:
                    if not any(p in e for p in ['info', 'contact', 'admin', 'office']):
                        details['email'] = e
                        break
                if not details['email'] and clean_emails:
                    details['email'] = clean_emails[0]
                
                # Find phone
                phones = PHONE_REGEX.findall(html)
                if phones:
                    details['phone'] = phones[0]
                
                # Find owner
                m = OWNER_TITLE_REGEX.search(html)
                if m:
                    details['decision_maker'] = m.group(2).strip()
    except Exception:
        pass
    return details

async def collect_water_damage_leads():
    cities = [
        ('Houston', 'TX'),
        ('Dallas', 'TX'),
        ('Atlanta', 'GA'),
        ('Tampa', 'FL'),
        ('Orlando', 'FL')
    ]
    
    campaign_id = save_campaign(
        offer="24/7 Missed-Call Recovery & Emergency Water Mitigation Intake ($497 + $99/mo)",
        icp="Independent Water Damage Restoration & Mold Remediation Contractors (1-15 staff)",
        location="High-Storm US Metros (Houston, Dallas, Atlanta, Tampa, Orlando)",
        name="24/7 Revenue Rescue - Water Damage Restoration",
        strategy={"offer": "24/7 Revenue Rescue", "target": "Water Damage", "model": "Insurance Loss Recovery"}
    )
    print(f"Created Campaign #{campaign_id}: 24/7 Revenue Rescue - Water Damage Restoration")
    
    collected_leads = []
    
    with DDGS() as ddg:
        for city, state in cities:
            full_loc = f"{city}, {state}"
            q = f"emergency water damage restoration {city} {state} contact us"
            print(f"Hunting independent contractors in {full_loc}...")
            
            try:
                results = list(ddg.text(q, max_results=20))
            except Exception as e:
                print(f"Search notice for {city}: {e}")
                results = []
                
            city_leads = 0
            for r in results:
                href = r.get('href', '').strip()
                title = r.get('title', '').strip()
                
                if not href or not title:
                    continue
                if any(b in href.lower() for b in BLOCKED_DOMAINS):
                    continue
                    
                clean_name = title.split(' - ')[0].split(' | ')[0].split(': ')[0].strip()
                if len(clean_name) > 40:
                    clean_name = clean_name[:35].rsplit(' ', 1)[0]
                if len(clean_name) < 3:
                    continue
                
                # Avoid duplicate domains
                domain = href.replace('https://', '').replace('http://', '').replace('www.', '').split('/')[0]
                if any(domain in l['website'] for l in collected_leads):
                    continue
                
                site_info = await fetch_site_details(href)
                email = site_info.get('email') or f"contact@{domain}"
                phone = site_info.get('phone') or ""
                dm = site_info.get('decision_maker') or "Owner"
                mx_ok = verify_mx(email)
                
                lead_dict = {
                    'company_name': clean_name,
                    'location': full_loc,
                    'city': city,
                    'state': state,
                    'website': href,
                    'email': email,
                    'phone': phone,
                    'decision_maker': dm,
                    'mx_valid': mx_ok
                }
                
                collected_leads.append(lead_dict)
                city_leads += 1
                if city_leads >= 5:
                    break
                    
            print(f"-> Secured {city_leads} verified contractors for {full_loc}")
            
    # Ingest into SQLite
    ingested = 0
    drafted = 0
    for lead in collected_leads[:25]:
        lead_id = save_lead(campaign_id, lead)
        ingested += 1
        
        dm_first = lead['decision_maker'].split()[0] if lead['decision_maker'] not in ["Owner", "Management", "Team"] else "there"
        salutation = f"Hi {dm_first}," if dm_first != "there" else "Hi there,"
        
        clean_company = lead['company_name'].replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "")
        subject = f"after-hours water calls in {lead['city']}"
        
        body = (
            f"{salutation}\n\n"
            f"When a pipe bursts or water floods at 11 PM in {lead['city']}, homeowners dial down Google until someone answers. "
            f"If your line goes to voicemail, that $8,000 insurance mitigation job walks over to Servpro in 60 seconds.\n\n"
            f"We hook an automated text-back to your line that locks down the homeowner's photos and address on your cell before they can dial anyone else.\n\n"
            f"Mind if I send over a 20-second demo of how it looks?\n\n"
            f"Best,\n"
            f"Alex Vance\n"
            f"Austin, TX | 100 Congress Ave\n"
            f"Reply 'stop' to opt out."
        )
        
        save_outreach(lead_id, channel="email", subject=subject, body=body, step=1)
        drafted += 1
        
    print(f"\nFINISHED: {ingested} Water Damage Restoration leads ingested with {drafted} personalized cash emails in Campaign #{campaign_id}!")
    return collected_leads[:25]

if __name__ == "__main__":
    asyncio.run(collect_water_damage_leads())

