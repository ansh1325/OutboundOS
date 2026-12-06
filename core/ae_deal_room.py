import json
from typing import Dict, Any, List
from database import get_connection


OBJECTION_PLAYBOOKS = {
    "answering_service": (
        "CONTEXT: Prospect mentions an answering service, live receptionist, or in-house phone coverage.\n"
        "HUMAN GUIDANCE: Validate genuinely without arguing or claiming their team misses calls. Never invent stats or percentages. "
        "Only if they seem open/curious, briefly note our tool sits quietly behind their line as a simple safety net ONLY if a call goes unanswered after hours—"
        "and NEVER challenge them if they seem happy with their setup."
    ),
    "too_busy": (
        "CONTEXT: Prospect says they are swamped / busy on job sites.\n"
        "HUMAN GUIDANCE: Empathize sincerely—being stretched thin in the field is completely understandable. "
        "Keep the note super short, zero pressure, mention nothing requires new apps from their crew (~48h setup on our end), and ask if circling back later makes more sense."
    ),
    "send_info": (
        "CONTEXT: Prospect asked to 'just send info' / 'email me details'.\n"
        "HUMAN GUIDANCE: Respect their request cleanly without pushing a call. Give a concise 2-sentence plain-text overview, "
        "attach the 1-pager or custom preview if not already sent, and leave the door open nicely."
    ),
    "skeptical_ai": (
        "CONTEXT: Prospect prefers human phone contact or dislikes robotic automation.\n"
        "HUMAN GUIDANCE: Agree wholeheartedly—robotic bots hurt trust during an emergency. "
        "Never pitch or argue if they made it clear they dislike automation; respect their boundary warmly."
    ),
    "free_trial": (
        "CONTEXT: Prospect asks for a free account, unpaid trial, or free pilot.\n"
        "HUMAN GUIDANCE: Do NOT offer unpaid free live setups—if a business doesn't pay, they rarely wire forwarding or validate value. "
        "Offer a free sample preview beforehand to inspect the caller flow, then launch paid with a 30-day full-refund satisfaction guarantee and month-to-month opt-out (no annual lock-in)."
    ),
}


class AEDealRoom:
    """
    Autonomous Account Executive (AE) Playbook & Pre-Call Deal Room:
    - Detects common B2B sales objections and injects respectful, zero-hype guidance.
    - Generates/updates a structured 15-Minute Pre-Call Deal Brief in `dossiers` when a prospect is MEETING_READY or ASYNC_DEAL_READY.
    """

    def get_objection_playbook(self, reply_text: str) -> str:
        low = (reply_text or "").lower()
        # Do not attach sales counter-playbooks to clear boundaries or polite closes
        if any(tok in low for tok in ("24/7", "answer every call", "all set", "no thanks", "not interested", "stop", "unsubscribe", "automated ai")):
            return ""
        matched: List[str] = []
        if any(k in low for k in ("answering service", "call center", "receptionist")):
            matched.append(OBJECTION_PLAYBOOKS["answering_service"])
        if any(k in low for k in ("too busy", "swamped", "slammed", "no time", "crazy right now", "on a job")):
            matched.append(OBJECTION_PLAYBOOKS["too_busy"])
        if any(k in low for k in ("send info", "send me info", "more info", "one pager", "details over email", "send me details")):
            matched.append(OBJECTION_PLAYBOOKS["send_info"])
        if any(k in low for k in ("robot", "bot", "automated", "personal touch")):
            matched.append(OBJECTION_PLAYBOOKS["skeptical_ai"])
        if any(k in low for k in ("for free", "free trial", "free pilot", "free test", "is it free")):
            matched.append(OBJECTION_PLAYBOOKS["free_trial"])
        return "\n\n".join(matched)

    def ensure_pre_call_deal_brief(
        self,
        lead: Dict[str, Any],
        intent: str,
        reply_text: str,
        thread_context: str = "",
        actions_taken: List[str] = None,
    ) -> None:
        """Creates or updates a structured AE Pre-Call Cheat Sheet in `dossiers` for hot/booked leads."""
        lead_id = lead.get("id")
        if not lead_id:
            return
        company = lead.get("company_name") or "Prospective Client"
        location = lead.get("location") or "USA"
        website = lead.get("website") or "N/A"
        actions_str = ", ".join(actions_taken or []) or "None"

        summary = (
            f"{company} ({location}) | Website: {website} | Stage: {intent}. "
            f"Latest prospect message: {(reply_text or '').strip()[:240]}"
        )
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
            "Pricing": "Anchor to 1 rescued water-loss job. Flexible baseline: $497 setup + $99/mo per line.",
            "Free Trial Ask": "No unpaid live accounts—offer free preview sample + 30-day money-back guarantee & month-to-month opt-out.",
            "Post-Close Onboarding": "Verify live call forwarding test on Day 1 immediately after close to ensure active usage.",
        })
        pricing_rec = "Baseline: $497 setup + $99/mo per line (full 30-day money-back guarantee + month-to-month opt-out, zero annual contract)."
        budget_tier = "Growth ($1k-$5k LTV)"
        from urllib.parse import urlencode
        demo_cue_url = f"http://127.0.0.1:8000/demo?{urlencode({'company': company, 'city': location})}"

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
