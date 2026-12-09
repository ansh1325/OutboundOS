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
    raw_base = (getattr(settings, "PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
    is_public_base = bool(raw_base and raw_base.startswith("http") and "localhost" not in raw_base.lower() and "127.0.0.1" not in raw_base)
    public_url = f"{raw_base}/audit/{funnel_slug}" if is_public_base else "(private walkthrough on request)"
    pain_points = audit_data.get("identified_pain_points", [])
    primary_pain = pain_points[0] if pain_points else "friction in mobile intake"
    load_time = audit_data.get("load_seconds")
    speed_note = f" (Measured response latency: {load_time}s)" if load_time is not None else ""
    recommended_angle = audit_data.get("recommended_angle", "")

    prompt = f"""
You are the world's highest-converting B2B agency outbound copywriter.
Write an authentic, human, non-salesy cold outreach sequence for {company_name}.

OUR AGENCY OFFER:
{offer}

PROSPECT DETAILS:
- Company Name: {company_name}
- Website: {website}
- Discovered Primary Friction: {primary_pain}{speed_note}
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
    if not isinstance(copy_result, dict):
        copy_result = {}

    subject = copy_result.get("email_subject") or f"quick observation: {company_name}"
    step1 = copy_result.get("email_step_1") or (
        f"Hey {company_name} team,\n\n"
        f"I built a small tool that sits behind a crew's main phone line so missed emergency calls trigger a quick text for the homeowner's address and a damage photo.\n\n"
        f"Open to a quick look, or already handled cleanly?"
    )
    step2 = copy_result.get("email_step_2") or (
        f"Hey, here is the overview we put together for {company_name}:\n{public_url}\n\n"
        f"Happy to answer any questions over email."
    )
    sms = copy_result.get("sms_message") or (
        f"Hey {company_name} team — put together a quick missed-call intake preview here: {public_url} - open to a quick look?"
    )
    linkedin = copy_result.get("linkedin_dm") or (
        f"Hey! Put together a quick missed-call photo intake preview for {company_name}. Happy to share the link if useful!"
    )

    return {
        "email_subject": subject,
        "email_step_1": step1,
        "email_step_2": step2,
        "sms_message": sms,
        "linkedin_dm": linkedin,
        "funnel_url": public_url
    }
