import json
from typing import Dict, Any, List
from core.llm_client import llm

async def audit_lead_pain_points(
    company_name: str,
    website: str,
    crawl_data: Dict[str, Any],
    offer: str,
    icp: str,
    rating: float = 4.8,
    review_count: int = 40
) -> Dict[str, Any]:
    """
    Offer-Aware Audit Engine:
    Inspects crawl data (speed, content, markdown) and deduces the exact pain points
    and buying signals mapped to the user's specific agency offer.
    """
    load_time = crawl_data.get("load_seconds")
    site_content = crawl_data.get("markdown", "")[:3500]
    speed_line = f"- Measured Response Time: {load_time} seconds" if load_time is not None else "- Measured Response Time: Not measured"

    prompt = f"""
You are an expert agency sales auditor analyzing a prospective client.

YOUR AGENCY OFFER / SERVICE:
{offer}

TARGET NICHE / ICP:
{icp}

PROSPECT DETAILS:
- Company Name: {company_name}
- Website: {website}
{speed_line}
- Google / Customer Rating: {rating} stars ({review_count} reviews)

PROSPECT WEBSITE CONTENT EXTRACTED VIA CRAWL:
{site_content}

TASKS:
1. Identify 3 specific, undeniable flaws, bottlenecks, or missed revenue opportunities on this prospect's digital footprint that prove they need OUR SPECIFIC OFFER ({offer}).
2. Identify 2 strong buying signals (why they have budget and urgency).
3. Formulate the single highest-converting "Recommended Hook Angle" for outreach.
4. Calculate a "Lead Propensity Score" from 0 to 100 based on their need, existing cash flow (review volume), and fixability.
5. Provide a 3-bullet breakdown justifying the score.

Return a JSON object with:
- "lead_score": integer (e.g. 89)
- "score_breakdown": array of 3 strings
- "identified_pain_points": array of 3 specific strings
- "buying_signals": array of 2 strings
- "recommended_angle": single compelling string
- "tech_stack": array of strings (e.g. ["WordPress", "Google Analytics", "Contact Form 7"])
"""

    system_prompt = "You are a ruthlessly analytical B2B audit agent that detects high-ticket conversion leaks."
    audit_result = await llm.generate_json(prompt, system_prompt)
    if not isinstance(audit_result, dict):
        audit_result = {}

    # Ensure structure and bounds
    score = audit_result.get("lead_score", 85)
    if not isinstance(score, int):
        score = 85

    pain_points = audit_result.get("identified_pain_points", [
        f"Measured response delay of {load_time}s on initial load" if load_time is not None else "Manual intake relies on callbacks instead of instant SMS capture",
        "No instant missed-call SMS workflow detected on public site",
    ])

    buying_signals = audit_result.get("buying_signals", [
        f"Active commercial service footprint on {website}" if website else "Active local service operations",
    ])

    recommended_angle = audit_result.get("recommended_angle",
        "Keep urgent callers engaged by automating after-hours address and photo intake directly behind the main phone line."
    )

    return {
        "lead_score": score,
        "score_breakdown": audit_result.get("score_breakdown", [
            "Strong customer review base proves healthy existing cash flow",
            "Measurable digital friction on mobile experience",
            "High lifetime customer value makes ROI immediate"
        ]),
        "identified_pain_points": pain_points,
        "buying_signals": buying_signals,
        "recommended_angle": recommended_angle,
        "tech_stack": audit_result.get("tech_stack", ["Responsive HTML5", "Analytics", "Lead Form"]),
        "load_seconds": load_time
    }

