from typing import Dict, Any, List
from core.llm_client import llm
from config import settings

async def generate_outreach_sequence(
    company_name: str,
    website: str,
    offer: str,
    audit_data: Dict[str, Any],
    funnel_slug: str
) -> Dict[str, Any]:
    """
    Generates high-converting permission-first outbound messaging:
    - Step 1: Soft permission hook (doesn't trigger spam filters with raw links)
    - Step 2: The direct teardown link & proof
    - SMS: Punchy conversational hook
    - LinkedIn: Direct peer observation
    """
    public_url = f"{settings.PUBLIC_BASE_URL}/audit/{funnel_slug}"
    pain_points = audit_data.get("identified_pain_points", [])
    primary_pain = pain_points[0] if pain_points else "friction in mobile intake"
    load_time = audit_data.get("load_seconds", 3.5)
    recommended_angle = audit_data.get("recommended_angle", "")

    prompt = f"""
You are the world's highest-converting B2B agency outbound copywriter.
Write an authentic, human, non-salesy cold outreach sequence for {company_name}.

OUR AGENCY OFFER:
{offer}

PROSPECT DETAILS:
- Company Name: {company_name}
- Website: {website}
- Discovered Primary Friction: {primary_pain} (Mobile response latency: {load_time}s)
- Custom Teardown Landing Page URL: {public_url}

OUTREACH STRATEGY RULES:
1. EMAIL STEP 1 (The Permission-First Hook - Under 75 words):
   - Subject: Ultra-casual, 3-4 lowercase words (e.g. "quick note: {company_name}", no spam triggers).
   - Body: Mention you noticed {primary_pain} on their mobile site. Tell them you put together a private 2-minute diagnostic teardown showing exactly how to fix it and recapture lost bookings.
   - Low-friction permission CTA: Ask "Mind if I send the 2-minute link over?" (DO NOT put the link in Step 1 so it lands 100% in the inbox!).
2. EMAIL STEP 2 (The Delivery / Bump 3 days later - Under 50 words):
   - Drop the personalized link ({public_url}) and ask if they had 5 minutes to walk through it.
3. SMS HOOK (Under 140 chars):
   - Casual, polite, conversational.
4. LINKEDIN DM:
   - Professional, peer-to-peer inquiry.

Return a JSON object with:
- "email_subject": string
- "email_step_1": string
- "email_step_2": string
- "sms_message": string
- "linkedin_dm": string
"""

    system_prompt = "You write cold outreach that feels like a 1-on-1 personalized email from a peer, never automated spam."
    copy_result = await llm.generate_json(prompt, system_prompt)

    subject = copy_result.get("email_subject") or f"quick observation: {company_name}"
    step1 = copy_result.get("email_step_1") or (
        f"Hey team,\n\n"
        f"Was reviewing {company_name}'s site and noticed {primary_pain} on mobile viewports.\n\n"
        f"We put together a private 2-minute diagnostic teardown showing the exact leak and how to fix it to recapture lost bookings.\n\n"
        f"Mind if I send the link over?\n\n"
        f"Best,\nGrowth Partner"
    )
    step2 = copy_result.get("email_step_2") or (
        f"Hey, here is the direct teardown page we put together for {company_name}:\n{public_url}\n\n"
        f"Let me know if you'd like us to walk through the implementation this week."
    )
    sms = copy_result.get("sms_message") or (
        f"Hey, noticed {company_name}'s site has noticeable friction on mobile booking. Put together a 60-sec fix - mind if I share the link?"
    )
    linkedin = copy_result.get("linkedin_dm") or (
        f"Hey! Came across {company_name} and put together a quick teardown on 3 spots you're losing warm inbound leads. Happy to send the link if you're open to it!"
    )

    return {
        "email_subject": subject,
        "email_step_1": step1,
        "email_step_2": step2,
        "sms_message": sms,
        "linkedin_dm": linkedin,
        "funnel_url": public_url
    }
