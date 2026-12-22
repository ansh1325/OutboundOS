import json
from typing import Dict, Any
from core.llm_client import llm

async def generate_gtm_strategy(
    offer: str,
    icp: str,
    location: str,
    *,
    conversion_goal: str = "",
    target_conversions: int = 0,
    trial_url: str = "",
) -> Dict[str, Any]:
    """Generates an offer-agnostic GTM strategy, search queries, conversion playbook, and audit criteria."""
    eff_goal = (conversion_goal or ("free_trial" if "trial" in (offer or "").lower() else "async_or_meeting_if_asked")).strip().lower()
    goal_line = f"CONVERSION GOAL: {eff_goal}" + (f" (Target: {int(target_conversions)})" if target_conversions else "")
    prompt = f"""
You are the world's elite B2B Go-To-Market (GTM) Autonomous Agent Strategist.
An agency or business has provided their Offer, Ideal Customer Profile (ICP), and Conversion Goal.

OFFER / SERVICE:
{offer}

TARGET ICP (Ideal Customer Profile):
{icp}

TARGET GEOGRAPHY / MARKET:
{location or 'Global / Major Metros'}

{goal_line}
HANDOFF RULE: AI converses humanly over email across multiple turns to answer questions, overcome objections, and close prospects directly into the free trial / signup (NEVER push a meeting unless the prospect asks). Only escalate to human when money/payment/purchase is discussed or a meeting is explicitly requested.

Generate a tailored GTM execution strategy. Return a JSON object with:
1. "target_category": A clean normalized category name.
2. "search_queries": Array of 3-5 high-intent search terms to discover these prospects (for OpenStreetMap, Google Maps, or Web).
3. "audit_criteria": Array of 4 specific technical, visual, or structural pain points to inspect that prove they need THIS specific offer.
4. "buying_signals": Array of 3 signals that indicate this prospect has money and urgency to buy.
5. "hook_angle": The core psychological angle for cold outreach (e.g. lost revenue, competitor pressure, speed-to-lead, authority).
6. "conversion_goal": "{eff_goal}"
7. "trial_close_playbook": Concise 2-sentence instructions on how to handle skeptical replies over email and smoothly close them into starting the free trial without requesting a call.
8. "pricing_tiers":
   - "starter": Quote and package description.
   - "growth": Quote and package description.
   - "enterprise": Quote and package description.
9. "optimal_send_windows": Array of 2-3 [start_hour, end_hour] decimal 24h ranges in the prospect's LOCAL timezone when this exact audience is most likely to read & reply (e.g. [[7.5, 9.5], [12.0, 13.75], [16.5, 18.75]] for field contractors, [[9.5, 11.5], [14.0, 16.5]] for SaaS/founders, [[14.0, 16.75]] for hospitality).
"""
    system_prompt = "You are a master GTM strategist who designs hyper-personalized autonomous acquisition and async trial conversion campaigns."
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
            "conversion_goal": eff_goal,
            "trial_close_playbook": "Answer questions directly in human tone, remove setup friction cleanly, and invite them to start the zero-risk free trial asynchronously without pushing calls.",
            "pricing_tiers": {
                "starter": "$1,500/month",
                "growth": "$3,000/month",
                "enterprise": "$5,000+/month"
            },
            "optimal_send_windows": [[8.5, 11.25], [13.5, 16.25]],
        }
    strategy.setdefault("conversion_goal", eff_goal)
    strategy.setdefault("handoff_policy", "money_or_meeting_only")
    if target_conversions:
        strategy["target_conversions"] = int(target_conversions)
    if trial_url:
        strategy["trial_url"] = trial_url.strip()
    if not strategy.get("optimal_send_windows"):
        from core.timezone_helper import resolve_audience_windows
        aud = resolve_audience_windows(industry=f"{icp} {offer}")
        strategy["optimal_send_windows"] = [list(w) for w in aud["windows"]]
    return strategy

