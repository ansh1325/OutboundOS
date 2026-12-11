import json
from typing import Dict, Any
from core.llm_client import llm

async def generate_gtm_strategy(offer: str, icp: str, location: str) -> Dict[str, Any]:
    """Generates an offer-agnostic GTM strategy, search queries, and audit criteria."""
    prompt = f"""
You are the world's elite B2B Go-To-Market (GTM) Autonomous Agent Strategist.
An agency or business has provided their Offer and Ideal Customer Profile (ICP).

OFFER / SERVICE:
{offer}

TARGET ICP (Ideal Customer Profile):
{icp}

TARGET GEOGRAPHY / MARKET:
{location or 'Global / Major Metros'}

Generate a tailored GTM execution strategy. Return a JSON object with:
1. "target_category": A clean normalized category name.
2. "search_queries": Array of 3-5 high-intent search terms to discover these prospects (for OpenStreetMap, Google Maps, or Web).
3. "audit_criteria": Array of 4 specific technical, visual, or structural pain points to inspect that prove they need THIS specific offer.
4. "buying_signals": Array of 3 signals that indicate this prospect has money and urgency to buy.
5. "hook_angle": The core psychological angle for cold outreach (e.g. lost revenue, competitor pressure, speed-to-lead, authority).
6. "pricing_tiers":
   - "starter": Quote and package description.
   - "growth": Quote and package description.
   - "enterprise": Quote and package description.
7. "optimal_send_windows": Array of 2-3 [start_hour, end_hour] decimal 24h ranges in the prospect's LOCAL timezone when this exact audience is most likely to read & reply (e.g. [[7.5, 9.5], [12.0, 13.75], [16.5, 18.75]] for field contractors, [[9.5, 11.5], [14.0, 16.5]] for SaaS/founders, [[14.0, 16.75]] for hospitality).
"""
    system_prompt = "You are a master GTM strategist who designs hyper-personalized agency acquisition campaigns."
    strategy = await llm.generate_json(prompt, system_prompt)
    
    # Ensure default structure if empty
    if not isinstance(strategy, dict) or "search_queries" not in strategy:
        strategy = {
            "target_category": icp,
            "search_queries": [f"{icp} in {location}", f"best {icp} {location}", f"{icp} company {location}"],
            "audit_criteria": [
                "Slow digital load time / mobile friction",
                "Absence of modern instant lead capture / conversion funnels",
                "Sub-optimal search presence or unoptimized local profile",
                "Missed follow-up mechanisms"
            ],
            "buying_signals": [
                "Active business with verified reviews / customer base",
                "Proven commercial intent with high-ticket services"
            ],
            "hook_angle": "Showcase exact revenue leakage and demonstrate the finished solution upfront",
            "pricing_tiers": {
                "starter": "$1,500/month",
                "growth": "$3,000/month",
                "enterprise": "$5,000+/month"
            },
            "optimal_send_windows": [[8.5, 11.25], [13.5, 16.25]],
        }
    if not strategy.get("optimal_send_windows"):
        from core.timezone_helper import resolve_audience_windows
        aud = resolve_audience_windows(industry=f"{icp} {offer}")
        strategy["optimal_send_windows"] = [list(w) for w in aud["windows"]]
    return strategy

