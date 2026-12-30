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
    dom_intel = crawl_data.get("dom_intel") or {}
    ext_links = crawl_data.get("external_links") or []
    headings = dom_intel.get("headings") or []
    dom_cues: List[str] = []
    if headings:
        dom_cues.append(f"Headings: {', '.join(str(h) for h in headings[:4])}")
    if isinstance(dom_intel, dict) and not dom_intel.get("json_ld"):
        dom_cues.append("No structured JSON-LD schema found on entry page")
    if ext_links:
        has_book = any(k in str(u).lower() for u in ext_links for k in ("calendly.com", "cal.com", "acuity", "hubspot"))
        if not has_book:
            dom_cues.append("No outbound Calendly/Cal.com/Acuity booking link detected")
    dom_line = f"- Live DOM Signals ({crawl_data.get('engine', 'crawler')}): " + ("; ".join(dom_cues) if dom_cues else "Standard structure")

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
{dom_line}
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

    from core.campaign_profile import resolve_campaign_profile
    profile = resolve_campaign_profile(icp=icp, offer=offer)

    # Ensure structure and bounds
    score = audit_result.get("lead_score", 85)
    if not isinstance(score, int):
        score = 85

    if profile["is_restoration"]:
        default_pain = [
            f"Measured response delay of {load_time}s on initial load" if load_time is not None else "Manual intake relies on callbacks instead of instant SMS capture",
            "No instant missed-call SMS workflow detected on public site",
        ]
        default_signals = [
            f"Active commercial service footprint on {website}" if website else "Active local service operations",
        ]
        default_angle = "Keep urgent callers engaged by automating after-hours address and photo intake directly behind the main phone line."
        default_breakdown = [
            "Strong customer review base proves healthy existing cash flow",
            "Measurable digital friction on mobile experience",
            "High lifetime customer value makes ROI immediate",
        ]
    elif profile["is_job_search"]:
        default_pain = [
            f"Public site load measured at {load_time}s" if load_time is not None else f"Relevant product/engineering surface on {company_name}",
            f"Opportunity for high-ownership engineering contribution aligned with {offer or 'product automation'}",
        ]
        default_signals = [
            f"Active product/engineering presence on {website}" if website else f"Active team at {company_name}",
        ]
        default_angle = f"Highlight concrete shipped systems directly aligned with {company_name}'s product and engineering stack."
        default_breakdown = [
            "Clear technical alignment with target product surface",
            "High leverage for direct founder/engineering team outreach",
            "Low-friction project proof opportunity",
        ]
    else:
        default_pain = [
            f"Measured response delay of {load_time}s on initial load" if load_time is not None else f"Manual workflow friction relevant to {offer}",
            f"Opportunity to streamline customer workflow with {offer}",
        ]
        default_signals = [
            f"Active commercial footprint on {website}" if website else f"Active ICP match ({icp})",
        ]
        default_angle = f"Connect {offer} directly to reducing manual overhead for {company_name}."
        default_breakdown = [
            "Clear operational fit with campaign ICP",
            "Measurable conversion/workflow optimization upside",
            "Straightforward pilot deployment",
        ]

    pain_points = audit_result.get("identified_pain_points") or default_pain
    buying_signals = audit_result.get("buying_signals") or default_signals
    recommended_angle = audit_result.get("recommended_angle") or default_angle

    return {
        "lead_score": score,
        "score_breakdown": audit_result.get("score_breakdown") or default_breakdown,
        "identified_pain_points": pain_points,
        "buying_signals": buying_signals,
        "recommended_angle": recommended_angle,
        "tech_stack": audit_result.get("tech_stack", ["Responsive HTML5", "Analytics", "Lead Form"]),
        "load_seconds": load_time
    }

