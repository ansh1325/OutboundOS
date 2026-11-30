import json
from database import save_campaign, save_lead, save_outreach, get_connection

def ingest_batch():
    campaign_id = save_campaign(
        offer="24/7 Missed-Call Recovery & Emergency Lead Intake ($597 setup + $149/mo)",
        icp="Owner-operated US Emergency Plumbing Contractors (1-15 staff)",
        location="US Metros: Dallas, Phoenix, Houston, Atlanta, Tampa",
        name="24/7 Revenue Rescue - US Plumbers",
        strategy={"offer": "24/7 Revenue Rescue", "target": "Emergency Plumbers", "model": "Hormozi Pragmatic"}
    )

    leads_data = [
        # Top 5 Priority
        {
            "company_name": "Bay Area Plumbing Inc.",
            "location": "Tampa, FL",
            "email": "info@bayareaplumbinginc.com",
            "website": "https://bayareaplumbinginc.com",
            "phone": "813-886-4357",
            "decision_maker": "Management",
            "observation": "your office has published weekday hours 8 AM–4 PM with a separate after-hours emergency line",
            "priority": True,
            "mx_valid": True
        },
        {
            "company_name": "Northern Plumbing Co.",
            "location": "Tampa, FL",
            "email": "inquiries@northern.plumbing",
            "website": "https://northern.plumbing",
            "phone": "813-568-1900",
            "decision_maker": "Jeremy Knipe",
            "observation": "Northern Plumbing operates conventional 8 AM–5 PM weekday hours alongside online booking",
            "priority": True,
            "mx_valid": True
        },
        {
            "company_name": "Precision Plumbing NTX",
            "location": "Dallas, TX",
            "email": "WorkOrders@precision-plumbing.com",
            "website": "https://precision-plumbing.com",
            "phone": "972-423-7473",
            "decision_maker": "Service Team",
            "observation": "you offer online scheduling, but same-day emergency requests require customers to call or email",
            "priority": True,
            "mx_valid": True
        },
        {
            "company_name": "Blake Plumbing Services",
            "location": "Houston, TX",
            "email": "contact@blakeplumbingservices.com",
            "website": "https://blakeplumbingservices.com",
            "phone": "832-755-1647",
            "decision_maker": "Bashan Blake",
            "observation": "you handle owner-operated residential plumbing across Houston as a Master Plumber",
            "priority": True,
            "mx_valid": True
        },
        {
            "company_name": "Turner Signature Plumbing",
            "location": "Atlanta, GA",
            "email": "eric@turnersignatureplumbing.com",
            "website": "https://turnersignatureplumbing.com",
            "phone": "404-948-4300",
            "decision_maker": "Eric Turner",
            "observation": "your office operates weekday hours 8 AM–6 PM with a dedicated 24/7 emergency service line",
            "priority": True,
            "mx_valid": True
        },
        # Rest of Surfaced Emails
        {
            "company_name": "Metro Flow Plumbing",
            "location": "Dallas, TX",
            "email": "metroflow@metroflowplumbing.com",
            "website": "https://metroflowplumbing.com",
            "phone": "214-328-7371",
            "decision_maker": "Team",
            "observation": "your main office is open 8 AM–5 PM while advertising 24/7 emergency dispatch",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Legendary Plumbing DFW",
            "location": "Dallas, TX",
            "email": "legendaryplumbing@outlook.com",
            "website": "https://legendaryplumbingdfw.com",
            "phone": "817-690-3335",
            "decision_maker": "Owner",
            "observation": "you advertise a real person answering emergency calls 24/7 across DFW",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Emergency Plumbing On Call",
            "location": "Dallas, TX",
            "email": "emergencyplumbingoncall@gmail.com",
            "website": "https://emergencyplumbingoncall.com",
            "phone": "214-740-5444",
            "decision_maker": "Dispatch",
            "observation": "you rely on a dedicated emergency phone line alongside an online quote form",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "M2 Plumbing & Drains",
            "location": "Dallas, TX",
            "email": "ServiceCall@MonroeOnCall.com",
            "website": "https://monroeoncall.com",
            "phone": "972-780-6088",
            "decision_maker": "Service Team",
            "observation": "your published office hours are 9 AM–5 PM with a separate line for emergency calls",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Value Plumbing Inc.",
            "location": "Atlanta, GA",
            "email": "valueplumbinginc@gmail.com",
            "website": "https://valueplumbinginc.com",
            "phone": "770-517-5777",
            "decision_maker": "Chris Scrocca",
            "observation": "Value Plumbing is family-owned with 24-hour emergency service",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Plumb Works Inc.",
            "location": "Atlanta, GA",
            "email": "jimmytheowl@plumbworksinc.com",
            "website": "https://plumbworksinc.com",
            "phone": "404-369-0268",
            "decision_maker": "Jimmy the Owl Team",
            "observation": "you publish a dedicated management team and emergency line for Atlanta homeowners",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Olin Plumbing Inc.",
            "location": "Tampa, FL",
            "email": "Info@OlinPlumbingInc.com",
            "website": "https://plumberstampa.com",
            "phone": "813-443-5820",
            "decision_maker": "Olin Family",
            "observation": "Olin Plumbing is family-owned and advertises 24/7/365 emergency service",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Son of a Plumber Inc.",
            "location": "Tampa, FL",
            "email": "JERRY@SONOFAPLUMBERINC.COM",
            "website": "https://sonofaplumberinc.com",
            "phone": "813-888-7667",
            "decision_maker": "Jerry",
            "observation": "you run a family-operated residential plumbing company serving the Tampa area",
            "priority": False,
            "mx_valid": True
        },
        {
            "company_name": "Tampa Bay Pro Plumbing",
            "location": "Tampa, FL",
            "email": "Tampabayproplumbing@gmail.com",
            "website": "https://tampabayproplumbing.com",
            "phone": "813-453-6111",
            "decision_maker": "Pro Team",
            "observation": "emergency calls are routed around the clock while standard inquiries use a contact form",
            "priority": False,
            "mx_valid": True
        },
        # Unsurfaced Public Emails (Phone/Contact Form verified)
        {
            "company_name": "Sayre Services",
            "location": "Dallas, TX",
            "email": "",
            "website": "https://sayreservices.com",
            "phone": "214-517-8558",
            "decision_maker": "Austin Sayre",
            "observation": "owner Austin Sayre personally operates and advertises 24/7 service",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Healthy Home Plumbing",
            "location": "Dallas, TX",
            "email": "",
            "website": "",
            "phone": "214-770-0700",
            "decision_maker": "Owner",
            "observation": "family-owned, owner-operated residential plumbing company in Dallas",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Simon's Plumbing",
            "location": "Phoenix, AZ",
            "email": "",
            "website": "https://simonsplumbingaz.com",
            "phone": "602-888-2999",
            "decision_maker": "Simon Cupi",
            "observation": "Simon Cupi personally operates the business and handles residential service",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Camelback Plumbing",
            "location": "Phoenix, AZ",
            "email": "",
            "website": "https://camelbackplumbing.com",
            "phone": "602-956-6548",
            "decision_maker": "Owner",
            "observation": "you offer after-hours emergency dispatch by call or text across Phoenix",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Delaney's Plumbing",
            "location": "Phoenix, AZ",
            "email": "",
            "website": "https://delaneysplumbingaz.com",
            "phone": "602-992-1200",
            "decision_maker": "Owner",
            "observation": "weekday hours are 8 AM–4:30 PM with weekends closed",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "AZ Precision Plumbing",
            "location": "Phoenix, AZ",
            "email": "",
            "website": "https://azprecisionplumbing.com",
            "phone": "602-540-9777",
            "decision_maker": "Arkadi Zverjako",
            "observation": "Master Plumber Arkadi Zverjako personally handles residential and commercial service",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Ocean Plumbing LLC",
            "location": "Phoenix, AZ",
            "email": "",
            "website": "",
            "phone": "602-413-4888",
            "decision_maker": "Owner",
            "observation": "family-owned and advertises 24/7 emergency plumbing service",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Davy Crockett Plumbing",
            "location": "Houston, TX",
            "email": "",
            "website": "https://davycrockettplumbing.com",
            "phone": "713-688-6600",
            "decision_maker": "Crockett Family",
            "observation": "family-owned Houston business advertising 24/7 emergency service",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Brawner Plumbing Service",
            "location": "Atlanta, GA",
            "email": "",
            "website": "",
            "phone": "770-449-6511",
            "decision_maker": "Charles Brawner",
            "observation": "Charles Brawner operates 3 service trucks across greater Atlanta",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "Bayshore Plumbing",
            "location": "Tampa, FL",
            "email": "",
            "website": "https://bayshoreplumbingtampa.com",
            "phone": "813-839-4444",
            "decision_maker": "Frank Delgado",
            "observation": "owner-operated with published weekday hours 8 AM–4:30 PM",
            "priority": False,
            "mx_valid": False
        },
        {
            "company_name": "EVERYDAYPLUMBER.com",
            "location": "Tampa, FL",
            "email": "",
            "website": "https://everydayplumber.com",
            "phone": "813-872-0200",
            "decision_maker": "Team",
            "observation": "office hours are 8 AM–5 PM while advertising live after-hours phone answering",
            "priority": False,
            "mx_valid": False
        }
    ]

    created = 0
    drafted = 0

    for lead in leads_data:
        lead_id = save_lead(campaign_id, lead)
        created += 1

        if lead["email"]:
            first_name = lead["decision_maker"].split()[0] if lead["decision_maker"] else "there"
            salutation = f"Hi {first_name}," if first_name not in ["Management", "Service", "Team", "Dispatch", "there"] else "Hi there,"
            
            clean_company = lead["company_name"].replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "")
            subject = f"after-hours calls at {clean_company.lower()}"
            
            body = (
                f"{salutation}\n\n"
                f"I noticed {lead['observation']}.\n\n"
                f"When a homeowner calls after hours and nobody can answer, what happens next?\n\n"
                f"I help plumbing contractors follow up with missed callers and capture emergency details.\n\n"
                f"Worth a quick example?\n\n"
                f"Best,\n"
                f"Alex Vance\n"
                f"Austin, TX | 100 Congress Ave\n"
                f"Reply 'stop' to opt out."
            )
            save_outreach(lead_id, channel="email", subject=subject, body=body, step=1)
            drafted += 1

    print(f"SUCCESS: Campaign #{campaign_id} created with {created} leads and {drafted} outreach drafts.")

if __name__ == "__main__":
    ingest_batch()
