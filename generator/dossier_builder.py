from typing import Dict, Any, List
from core.llm_client import llm

async def build_pre_call_dossier(
    company_name: str,
    website: str,
    offer: str,
    icp: str,
    audit_data: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Builds the executive sales briefing & dynamic pricing guide
    before the sales rep hops on the scheduled call with the prospect.
    """
    load_time = audit_data.get("load_seconds", 3.5)
    pain_points = audit_data.get("identified_pain_points", [])
    buying_signals = audit_data.get("buying_signals", [])
    score = audit_data.get("lead_score", 85)

    prompt = f"""
You are the master executive sales coach for an agency.
A prospective client ({company_name}) has booked a discovery call on our calendar.
Prepare a 1-page tactical executive sales dossier and dynamic pricing playbook.

OFFER BEING SOLD:
{offer}

CLIENT PROFILE:
- Company Name: {company_name}
- Website: {website}
- Discovered Friction / Bottlenecks: {pain_points}
- Buying Signals: {buying_signals}
- Opportunity Score: {score}/100

GENERATE:
1. "company_summary": 2-sentence executive summary of who they are and where they stand.
2. "key_pain_points": 3 bullets detailing what hurts them most right now and how it costs them money.
3. "conversation_openers": 3 high-leverage diagnostic questions to ask in the first 5 minutes to get them nodding.
4. "budget_tier": Estimated spending tier (e.g. "$2,500 - $5,000/mo capacity").
5. "pricing_recommendation":
   - "starter_package": Name, price, and deliverables (e.g. "$1,500/mo setup + maintenance").
   - "growth_package": Main recommended offer (e.g. "$3,000/mo full turnkey transformation").
   - "premium_package": High-ticket scale tier (e.g. "$5,000/mo + rev share / performance bonus").
6. "objection_handlers": Array of 2 common objections they will raise and the exact counter-reframe.

Return a JSON object matching these keys.
"""

    system_prompt = "You prepare high-ticket sales reps to close deals with supreme confidence."
    dossier = await llm.generate_json(prompt, system_prompt)

    # Defaults
    if not isinstance(dossier, dict) or "conversation_openers" not in dossier:
        dossier = {
            "company_summary": f"{company_name} is an active operator with established demand, but experiencing conversion leakage on modern digital intakes.",
            "key_pain_points": pain_points,
            "conversation_openers": [
                f"When a customer visits {company_name} on their phone after 6 PM, what is the exact intake workflow?",
                "Did you realize your mobile experience currently takes over 3 seconds to register a click?",
                "If we could capture just 5 to 10 additional appointments every month from your existing traffic, what would that be worth to your bottom line?"
            ],
            "budget_tier": "$3,000 - $6,000/mo capacity",
            "pricing_recommendation": {
                "starter_package": "$1,500/mo - Core Intake & Conversion System",
                "growth_package": "$3,000/mo - Full Turnkey Growth & Speed Engine (Recommended)",
                "premium_package": "$5,000/mo - Complete Omnichannel Dominance + Rev Share"
            },
            "objection_handlers": [
                {
                    "objection": "We already have an in-house team / current agency.",
                    "counter": "That's great! We don't replace them—we plug the conversion leaks they aren't monitoring. Look at this 3-second latency: that's directly costing you leads today."
                },
                {
                    "objection": "Is this going to take up a lot of my time?",
                    "counter": "Zero. We handle 100% of the build, migration, and optimization autonomously. You just show up to the appointments we book."
                }
            ]
        }

    return dossier

