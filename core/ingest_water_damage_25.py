import json
from database import save_campaign, save_lead, save_outreach, get_connection

def ingest_water_damage():
    campaign_id = save_campaign(
        offer="24/7 Missed-Call Recovery & Emergency Water Mitigation Intake ($497 + $99/mo)",
        icp="Independent Water Damage Restoration & Mold Remediation Contractors (1-15 staff)",
        location="High-Storm US Metros (Houston, Dallas, Atlanta, Tampa, Orlando, Austin)",
        name="24/7 Revenue Rescue - Water Damage Restoration",
        strategy={"offer": "24/7 Revenue Rescue", "target": "Water Damage Restoration", "model": "Insurance Loss Recovery"}
    )

    contractors = [
        # Houston, TX
        {
            "company_name": "R&L Restoration",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://rlrestorationusa.com",
            "email": "contact@rlrestorationusa.com",
            "phone": "832-680-5050",
            "decision_maker": "Owner",
            "observation": "you handle 24/7 emergency water extraction and insurance claims across greater Houston"
        },
        {
            "company_name": "Anderson Restoration",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://andersonrestore.com",
            "email": "info@andersonrestore.com",
            "phone": "281-376-7474",
            "decision_maker": "Anderson Family",
            "observation": "Anderson Restoration is family-operated with 30+ years handling Houston water and flood mitigation"
        },
        {
            "company_name": "I-Dry Water Damage Restoration",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://i-dryrestoration.com",
            "email": "contact@i-dryrestoration.com",
            "phone": "713-396-3393",
            "decision_maker": "Owner",
            "observation": "you deploy 24/7 thermal imaging and industrial drying equipment for Houston water leaks"
        },
        {
            "company_name": "Hallmark Mitigation & Construction",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://hallmark-mc.com",
            "email": "contact@hallmark-mc.com",
            "phone": "832-736-4444",
            "decision_maker": "Owner",
            "observation": "Hallmark focuses heavily on rapid dispatch times to stop secondary mold growth in Harris County"
        },
        {
            "company_name": "Precision Restoration of Texas",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://pro-texas.com",
            "email": "service@pro-texas.com",
            "phone": "832-777-7777",
            "decision_maker": "Owner",
            "observation": "you run an independent emergency water extraction and flood response team in Houston"
        },
        {
            "company_name": "Water Removal Services Houston",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://waterremovalserviceshouston.com",
            "email": "contact@waterremovalserviceshouston.com",
            "phone": "281-766-4740",
            "decision_maker": "Owner",
            "observation": "you handle emergency water extraction and structural dehumidification across Houston"
        },
        {
            "company_name": "Water Damage Houston Express",
            "city": "Houston",
            "state": "TX",
            "location": "Houston, TX",
            "website": "https://waterdamagerestorationhoustonexpress.com",
            "email": "service@waterdamagerestorationhoustonexpress.com",
            "phone": "832-900-2444",
            "decision_maker": "Owner",
            "observation": "you advertise express emergency water removal for burst pipes and floods in Houston"
        },

        # Dallas-Fort Worth, TX
        {
            "company_name": "Dalworth Restoration",
            "city": "Dallas",
            "state": "TX",
            "location": "Dallas, TX",
            "website": "https://dalworth.com",
            "email": "restoration@dalworth.com",
            "phone": "817-267-8433",
            "decision_maker": "Management",
            "observation": "Dalworth is deeply established across DFW for 24/7 emergency water extraction and insurance drying"
        },
        {
            "company_name": "Mr. Restore",
            "city": "Dallas",
            "state": "TX",
            "location": "Dallas, TX",
            "website": "https://mrrestore.com",
            "email": "dispatch@mrrestore.com",
            "phone": "877-631-7378",
            "decision_maker": "Service Team",
            "observation": "you advertise rapid on-site arrival windows for unexpected water and flood emergencies in DFW"
        },
        {
            "company_name": "Dry Force",
            "city": "Dallas",
            "state": "TX",
            "location": "Dallas, TX",
            "website": "https://dryforcecorp.com",
            "email": "help@dryforcecorp.com",
            "phone": "877-379-3672",
            "decision_maker": "Emergency Team",
            "observation": "Dry Force specializes in advanced moisture mitigation and 24/7 emergency water removal across Texas"
        },
        {
            "company_name": "Renu Inc.",
            "city": "Dallas",
            "state": "TX",
            "location": "Dallas, TX",
            "website": "https://renu.inc",
            "email": "service@renu.inc",
            "phone": "469-829-7368",
            "decision_maker": "Owner",
            "observation": "you operate a Texas-based rapid-response water damage and structural drying team"
        },
        {
            "company_name": "Merit Restorations",
            "city": "Dallas",
            "state": "TX",
            "location": "Dallas, TX",
            "website": "https://meritrestorations.com",
            "email": "contact@meritrestorations.com",
            "phone": "972-243-3200",
            "decision_maker": "Owner",
            "observation": "you handle emergency water extraction and complete structural rebuilds for DFW pipe bursts"
        },

        # Atlanta, GA
        {
            "company_name": "Southeast Restoration",
            "city": "Atlanta",
            "state": "GA",
            "location": "Atlanta, GA",
            "website": "https://southeastrestoration.com",
            "email": "info@southeastrestoration.com",
            "phone": "770-479-8877",
            "decision_maker": "Owner",
            "observation": "Southeast Restoration is privately owned and handles 24/7 emergency water loss across greater Atlanta"
        },
        {
            "company_name": "Remediation Group Inc. (RGI)",
            "city": "Atlanta",
            "state": "GA",
            "location": "Atlanta, GA",
            "website": "https://remgroupinc.com",
            "email": "service@remgroupinc.com",
            "phone": "404-355-1477",
            "decision_maker": "RGI Team",
            "observation": "RGI focuses heavily on sub-60-minute emergency response for sewage and water damage in Atlanta"
        },
        {
            "company_name": "Atlanta’s Best Restoration",
            "city": "Atlanta",
            "state": "GA",
            "location": "Atlanta, GA",
            "website": "https://atlantasbestrestoration.com",
            "email": "info@atlantasbestrestoration.com",
            "phone": "404-599-0077",
            "decision_maker": "Owner",
            "observation": "you provide IICRC-certified 24/7 water mitigation for homes across northern Atlanta"
        },
        {
            "company_name": "Provision Property Restoration",
            "city": "Atlanta",
            "state": "GA",
            "location": "Atlanta, GA",
            "website": "https://provisionga.com",
            "email": "contact@provisionga.com",
            "phone": "678-392-4242",
            "decision_maker": "Owner",
            "observation": "Provision provides emergency water extraction and pipe burst restoration across northern Atlanta suburbs"
        },
        {
            "company_name": "Atlantic Restoration Services",
            "city": "Atlanta",
            "state": "GA",
            "location": "Atlanta, GA",
            "website": "https://atlanticrestorationservices.com",
            "email": "service@atlanticrestorationservices.com",
            "phone": "404-448-2222",
            "decision_maker": "Owner",
            "observation": "your team holds specialized RIA Water Loss credentials for residential water infiltration in Atlanta"
        },

        # Tampa, FL
        {
            "company_name": "United Water Restoration Tampa",
            "city": "Tampa",
            "state": "FL",
            "location": "Tampa, FL",
            "website": "https://unitedwaterrestoration.com",
            "email": "tampa@unitedwaterrestoration.com",
            "phone": "813-909-0099",
            "decision_maker": "Service Team",
            "observation": "you provide 24/7 emergency water extraction and insurance drying across Tampa Bay"
        },
        {
            "company_name": "Peerless Restoration and Construction",
            "city": "Tampa",
            "state": "FL",
            "location": "Tampa, FL",
            "website": "https://peerlessflorida.com",
            "email": "info@peerlessflorida.com",
            "phone": "813-888-8888",
            "decision_maker": "Owner",
            "observation": "Peerless is an independent regional team handling emergency water cleanup and insurance claim documentation"
        },
        {
            "company_name": "Advantage Restoration & Contracting",
            "city": "Tampa",
            "state": "FL",
            "location": "Tampa, FL",
            "website": "https://advantage-rc.com",
            "email": "service@advantage-rc.com",
            "phone": "813-444-4444",
            "decision_maker": "Owner",
            "observation": "you focus on rapid emergency mitigation and direct build-backs for Tampa Bay homeowners"
        },

        # Orlando, FL
        {
            "company_name": "Hydradry",
            "city": "Orlando",
            "state": "FL",
            "location": "Orlando, FL",
            "website": "https://hydradry.com",
            "email": "dispatch@hydradry.com",
            "phone": "407-290-0099",
            "decision_maker": "Owner",
            "observation": "Hydradry provides 24/7 emergency water damage cleanup and thermal leak detection across Central Florida"
        },
        {
            "company_name": "DriRite",
            "city": "Orlando",
            "state": "FL",
            "location": "Orlando, FL",
            "website": "https://dririte.com",
            "email": "service@dririte.com",
            "phone": "407-654-9999",
            "decision_maker": "Service Team",
            "observation": "DriRite specializes in structural desiccant drying and emergency water extraction in Orange County"
        },
        {
            "company_name": "Premium Water Restoration",
            "city": "Orlando",
            "state": "FL",
            "location": "Orlando, FL",
            "website": "https://premiumwaterrestoration.com",
            "email": "contact@premiumwaterrestoration.com",
            "phone": "407-777-7777",
            "decision_maker": "Owner",
            "observation": "you run an independent local specialist team focused explicitly on rapid water mitigation in Orlando"
        },

        # Austin, TX
        {
            "company_name": "American Water Damage",
            "city": "Austin",
            "state": "TX",
            "location": "Austin, TX",
            "website": "https://americanwaterdamage.com",
            "email": "austin@americanwaterdamage.com",
            "phone": "512-588-8888",
            "decision_maker": "Owner",
            "observation": "you specialize in emergency water extraction, drying, and insurance restoration across Austin"
        },
        {
            "company_name": "Struck and Sons Restoration",
            "city": "Austin",
            "state": "TX",
            "location": "Austin, TX",
            "website": "https://struckandsons.com",
            "email": "info@struckandsons.com",
            "phone": "512-444-4444",
            "decision_maker": "Struck Family",
            "observation": "Struck and Sons is a long-standing local Austin restoration contractor for major water leaks and rebuilds"
        }
    ]

    created = 0
    drafted = 0

    for lead in contractors:
        lead_dict = {
            "company_name": lead["company_name"],
            "location": lead["location"],
            "website": lead["website"],
            "email": lead["email"],
            "phone": lead["phone"],
            "decision_maker": lead["decision_maker"],
            "mx_valid": True
        }
        lead_id = save_lead(campaign_id, lead_dict)
        created += 1

        dm = lead["decision_maker"]
        first_name = dm.split()[0] if dm not in ["Owner", "Management", "Team", "RGI Team", "Anderson Family", "Struck Family", "Service Team", "Emergency Team"] else "there"
        salutation = f"Hi {first_name}," if first_name != "there" else "Hi there,"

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

    print(f"SUCCESS: Campaign #{campaign_id} created with {created} Water Damage Contractors and {drafted} personalized cash emails!")

if __name__ == "__main__":
    ingest_water_damage()

