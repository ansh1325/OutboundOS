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
    load_time = audit_data.get("load_seconds")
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

    from core.campaign_profile import resolve_campaign_profile
    profile = resolve_campaign_profile(icp=icp, offer=offer)

    # Mode-aware defaults
    if not isinstance(dossier, dict) or "conversation_openers" not in dossier:
        if profile["is_restoration"]:
            dossier = {
                "company_summary": f"{company_name} is an active operator with established demand, but experiencing conversion leakage on modern digital intakes.",
                "key_pain_points": pain_points,
                "conversation_openers": [
                    f"When a homeowner calls {company_name} after hours while crews are out, what happens next?",
                    "Are missed or after-hours calls currently rolling to voicemail or an answering service?"
                ],
                "budget_tier": "Small-to-midsize restoration operator",
                "pricing_recommendation": {
                    "standard": "$497 one-time setup + $99/mo per dispatch line (no long-term lock-in, negotiable by fleet size)"
                },
                "objection_handlers": [
                    {
                        "objection": "We already have an answering service.",
                        "counter": "Sits quietly behind your existing forwarding ONLY if a call goes unanswered, grabbing homeowner address & photo via text."
                    },
                    {
                        "objection": "Is this going to take up a lot of my time?",
                        "counter": "About ~48 hours setup on our side behind your current forwarding—zero apps for crews."
                    }
                ]
            }
        elif profile["is_job_search"]:
            dossier = {
                "company_summary": f"{company_name} matches target engineering/product focus ({icp}).",
                "key_pain_points": pain_points,
                "conversation_openers": [
                    f"Where could extra engineering ownership move the needle fastest at {company_name} right now?",
                    "Would sharing a brief architecture walkthrough or taking on a scoped trial task help evaluate fit?",
                ],
                "budget_tier": "Candidate / Engineering Role",
                "pricing_recommendation": {
                    "standard": f"Candidate outreach aligned with: {profile['offer']}"
                },
                "objection_handlers": [
                    {
                        "objection": "Not actively hiring for this exact title right now.",
                        "counter": "Happy to stay connected or contribute to a small scoped engineering project when bandwidth opens up."
                    }
                ]
            }
        else:
            dossier = {
                "company_summary": f"{company_name} is an active B2B prospect aligned with {profile['icp']}.",
                "key_pain_points": pain_points,
                "conversation_openers": [
                    f"How is {company_name} handling this workflow internally today?",
                    f"What outcome would make {profile['offer']} an obvious win this quarter?",
                ],
                "budget_tier": f"B2B ICP ({profile['icp']})",
                "pricing_recommendation": {
                    "standard": f"Tailored to campaign scope: {profile['offer']}"
                },
                "objection_handlers": [
                    {
                        "objection": "We already handle this internally.",
                        "counter": "Lightweight pilot sits alongside your current stack without disrupting working processes."
                    },
                    {
                        "objection": "We are short on implementation bandwidth.",
                        "counter": "Done-for-you onboarding minimizes lift from your internal team."
                    }
                ]
            }

    return dossier

