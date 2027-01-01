import json
from typing import Dict, Any, List
from database import get_connection


OBJECTION_PLAYBOOKS = {
    "answering_service": (
        "CONTEXT: Prospect mentions an answering service, live receptionist, or in-house coverage.\n"
        "HUMAN GUIDANCE: Validate genuinely without arguing or claiming their team fails. Never invent stats or percentages. "
        "Only if they seem open/curious, briefly note how our workflow complements what they run without disrupting their process—"
        "and NEVER challenge them if they seem happy with their setup."
    ),
    "too_busy": (
        "CONTEXT: Prospect says they are swamped / busy right now.\n"
        "HUMAN GUIDANCE: Empathize sincerely—being stretched thin is completely understandable. "
        "Keep the note super short, zero pressure, mention nothing adds work for their staff, and ask if circling back later makes more sense."
    ),
    "send_info": (
        "CONTEXT: Prospect asked to 'just send info' / 'email me details'.\n"
        "HUMAN GUIDANCE: Respect their request cleanly without pushing a call. Give a concise 2-sentence plain-text overview, "
        "attach a brief overview/preview if helpful and not already sent, and leave the door open nicely."
    ),
    "skeptical_ai": (
        "CONTEXT: Prospect prefers human contact or dislikes robotic automation.\n"
        "HUMAN GUIDANCE: Agree wholeheartedly—robotic bots hurt trust. "
        "Never pitch or argue if they made it clear they dislike automation; respect their boundary warmly."
    ),
    "free_trial": (
        "CONTEXT: Prospect asks about trying it free / free pilot / free trial.\n"
        "HUMAN GUIDANCE: Warmly confirm the zero-risk free trial upfront so they can see real value without paying first. "
        "Keep friction near zero, explain clearly how they can activate/test it directly over email without hopping on any call, and offer the easiest 1-step way to get their trial started."
    ),
    "already_have_tool": (
        "CONTEXT: Prospect says they already use a CRM, ticketing tool, or existing software.\n"
        "HUMAN GUIDANCE: Never trash or argue against their existing tool. Acknowledge smoothly that our workflow works alongside what they already run "
        "without disrupting their team, highlight the exact missing edge case, and invite a quick zero-risk free trial test."
    ),
}


class AEDealRoom:
    """
    Autonomous Account Executive (AE) Playbook & Pre-Call Deal Room:
    - Detects common objections and injects respectful, zero-hype guidance.
    - Generates/updates a campaign-aware Pre-Call Deal / Opportunity Brief in `dossiers`.
    """

    def get_objection_playbook(self, reply_text: str, profile: Dict[str, Any] = None) -> str:
        low = (reply_text or "").lower()
        # Do not attach sales counter-playbooks to clear boundaries or polite closes
        if any(tok in low for tok in ("24/7", "answer every call", "all set", "no thanks", "not interested", "stop", "unsubscribe", "automated ai")):
            return ""
        if profile and profile.get("is_job_search"):
            return ""
        matched: List[str] = []
        if (not profile or profile.get("is_restoration", True)) and any(k in low for k in ("answering service", "call center", "receptionist")):
            matched.append(OBJECTION_PLAYBOOKS["answering_service"])
        if any(k in low for k in ("too busy", "swamped", "slammed", "no time", "crazy right now", "on a job")):
            matched.append(OBJECTION_PLAYBOOKS["too_busy"])
        if any(k in low for k in ("send info", "send me info", "more info", "one pager", "details over email", "send me details")):
            matched.append(OBJECTION_PLAYBOOKS["send_info"])
        if any(k in low for k in ("robot", "bot", "automated", "personal touch")):
            matched.append(OBJECTION_PLAYBOOKS["skeptical_ai"])
        if any(k in low for k in ("already use", "already have", "crm", "servicetitan", "jobber", "housecall", "another tool", "existing software")):
            matched.append(OBJECTION_PLAYBOOKS["already_have_tool"])
        if (not profile or profile.get("is_restoration", True) or profile.get("conversion_goal") == "free_trial") and any(
            k in low for k in ("for free", "free trial", "free pilot", "free test", "is it free", "try free", "try it")
        ):
            matched.append(OBJECTION_PLAYBOOKS["free_trial"])
        return "\n\n".join(matched)

    def ensure_pre_call_deal_brief(
        self,
        lead: Dict[str, Any],
        intent: str,
        reply_text: str,
        thread_context: str = "",
        actions_taken: List[str] = None,
        profile: Dict[str, Any] = None,
    ) -> None:
        """Creates or updates a structured campaign-aware Deal / Opportunity Brief in `dossiers`."""
        lead_id = lead.get("id")
        if not lead_id:
            return
        from core.campaign_profile import resolve_profile_for_lead
        prof = profile or resolve_profile_for_lead(lead)
        company = lead.get("company_name") or "Prospective Contact"
        location = lead.get("location") or "Global"
        website = lead.get("website") or "N/A"
        actions_str = ", ".join(actions_taken or []) or "None"
        offer = prof.get("offer") or "Custom B2B solution"

        summary = (
            f"{company} ({location}) | Website: {website} | Stage: {intent}. "
            f"Latest message: {(reply_text or '').strip()[:240]}"
        )
        from urllib.parse import urlencode
        if prof.get("is_job_search"):
            openers = json.dumps([
                f"Reference concrete systems built for {company}'s stack and ask what technical bottleneck the team needs help with this quarter.",
                f"Share relevant portfolio/GitHub walkthrough concisely and align on internship/role scope.",
            ])
            pain_points = json.dumps(["Engineering bandwidth & high-ownership execution", f"Role/stack alignment ({prof.get('icp', 'Engineering')})"])
            objection_handlers = json.dumps({
                "Timing": "Flexible start window and fast ramp-up via concrete pilot contribution.",
                "Proof": "Share live repository links and architecture walkthroughs upfront.",
            })
            pricing_rec = "Career / Internship Opportunity (Personal Interview Follow-Up)"
            budget_tier = "Candidate Opportunity"
            demo_cue_url = prof.get("proof_url") or website
        elif not prof.get("is_restoration", True):
            openers = json.dumps([
                f"Walk me through how {company} handles this today and what would make {offer} immediately valuable.",
                f"Confirm primary decision-maker and ideal timeline for a brief walkthrough.",
            ])
            pain_points = json.dumps([f"Bottleneck targeted by: {offer}", f"ICP focus: {prof.get('icp', 'B2B team')}"])
            objection_handlers = json.dumps({
                "Too Busy": "Zero heavy setup lift on client staff; concise scope validation first.",
                "Already In-House": "Complement existing team capacity without disrupting working tools.",
            })
            pricing_rec = f"Aligned to campaign scope ({offer})"
            budget_tier = "Custom B2B Scope"
            demo_cue_url = prof.get("proof_url") or website
        else:
            openers = json.dumps([
                f"Qualify first: how often do late or busy-hour calls hit voicemail at {company} right now, and who decides on going live?",
                "Walk me through what happens when a homeowner calls while your on-call team is already tied up—is fixing that an active priority this month?",
            ])
            pain_points = json.dumps([
                "After-hours & busy-line missed emergency calls",
                "Slow manual address & damage photo intake",
            ])
            objection_handlers = json.dumps({
                "Answering Service": "Backup strictly on missed/overflow calls; captures address + photo promptly.",
                "Pricing": "7-day free trial on their company phone, then $97/mo only if they keep it (no contract).",
                "Free Trial Ask": "Try it completely free for 7 days on your phone; only pay $97/mo if you keep it.",
                "Post-Close Onboarding": "Verify live call forwarding test on Day 1 immediately after close to ensure active usage.",
            })
            pricing_rec = "7-day free trial on your phone, then $97/mo only if you keep it (month-to-month, zero contract)."
            budget_tier = "Growth ($1k+ LTV / $97/mo)"
            from config import settings
            pub_base = (getattr(settings, "PUBLIC_BASE_URL", "") or "http://127.0.0.1:8000").strip().rstrip("/")
            demo_cue_url = f"{pub_base}/demo?{urlencode({'company': company, 'city': location})}"

        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT id FROM dossiers WHERE lead_id = ? LIMIT 1", (lead_id,))
            existing = cursor.fetchone()
            notes_val = (
                f"Actions completed: {actions_str}\n"
                f"Custom Demo Screen URL (for personal Loom / preview): {demo_cue_url}\n\n"
                f"{thread_context[:550]}"
            )
            if existing:
                cursor.execute("""
                UPDATE dossiers
                SET company_summary = ?,
                    meeting_notes = ?,
                    pricing_recommendation = COALESCE(pricing_recommendation, ?)
                WHERE lead_id = ?
                """, (summary, notes_val, pricing_rec, lead_id))
            else:
                cursor.execute("""
                INSERT INTO dossiers (
                    lead_id, company_summary, key_pain_points, conversation_openers,
                    budget_tier, pricing_recommendation, objection_handlers, meeting_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    lead_id, summary, pain_points, openers,
                    budget_tier, pricing_rec, objection_handlers,
                    notes_val,
                ))
            conn.commit()
        finally:
            conn.close()


ae_deal_room = AEDealRoom()
