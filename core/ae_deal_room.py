import json
from typing import Dict, Any, List
from database import get_connection


OBJECTION_PLAYBOOKS = {
    "answering_service": (
        "OBJECTION DETECTED: Prospect already uses an answering service / call center.\n"
        "AE COUNTER-PLAYBOOK: Validate their setup (answering services are great for live daytime triage). "
        "Explain the specific gap: when an answering service puts a stressed homeowner on hold or takes 2-3 mins to write down details, "
        "20-30% hang up or don't send a damage photo. Our system sits silently behind their existing line ONLY when calls go unanswered, "
        "texting in 15s to grab the address + photo so their tech knows the scope before calling back."
    ),
    "too_busy": (
        "OBJECTION DETECTED: Prospect says they are slammed / too busy on job sites.\n"
        "AE COUNTER-PLAYBOOK: Empathize directly—being swamped on active dry-outs is the exact reason overflow calls slip through. "
        "Note that setup takes ~48 hours on our end with minimal effort from their crew (no new apps, no new phone numbers). "
        "Offer to send a 25-second walkthrough or 1-pager they can glance at between jobs."
    ),
    "send_info": (
        "OBJECTION DETECTED: Prospect asked to 'just send info' / 'email me details'.\n"
        "AE COUNTER-PLAYBOOK: Never push for a call yet. Give a crisp 2-sentence plain-text summary of how it plugs behind their "
        "existing dispatch number, attach the 1-pager or custom mockup if not sent yet, and ask one low-friction operational question "
        "(e.g., 'How do you currently catch calls when everyone is on a loss?')."
    ),
    "skeptical_ai": (
        "OBJECTION DETECTED: Prospect is skeptical of automated/AI texts feeling robotic to homeowners.\n"
        "AE COUNTER-PLAYBOOK: Agree that robotic bots hurt trust during a water emergency. Explain that the 15-second SMS is a simple, "
        "warm branded check-in from their own company name asking for the address and a quick photo—and an actual human on-call tech gets "
        "the tap-to-call alert immediately."
    ),
}


class AEDealRoom:
    """
    Autonomous Account Executive (AE) Playbook & Pre-Call Deal Room:
    - Detects common B2B sales objections and injects proven AE counter-playbooks.
    - Generates/updates a structured 15-Minute Pre-Call Deal Brief in `dossiers` when a prospect is MEETING_READY or ASYNC_DEAL_READY.
    """

    def get_objection_playbook(self, reply_text: str) -> str:
        low = (reply_text or "").lower()
        matched: List[str] = []
        if any(k in low for k in ("answering service", "call center", "receptionist", "we already have", "already covered", "we use")):
            matched.append(OBJECTION_PLAYBOOKS["answering_service"])
        if any(k in low for k in ("too busy", "swamped", "slammed", "no time", "crazy right now", "on a job")):
            matched.append(OBJECTION_PLAYBOOKS["too_busy"])
        if any(k in low for k in ("send info", "send me info", "more info", "one pager", "details over email", "send me details")):
            matched.append(OBJECTION_PLAYBOOKS["send_info"])
        if any(k in low for k in ("robot", "ai", "automated", "spam", "personal touch", "homeowner")):
            matched.append(OBJECTION_PLAYBOOKS["skeptical_ai"])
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
            f"Saw you replied on {intent.lower().replace('_', ' ')}—how are after-hours overflow calls routed at {company} right now?",
            "Walk me through what happens when a homeowner calls while your lead tech is already on a wet dry-out.",
        ])
        pain_points = json.dumps([
            "After-hours & busy-line missed emergency calls",
            "Slow manual address & damage photo intake",
        ])
        objection_handlers = json.dumps({
            "Answering Service": "Sits behind existing line only on missed/overflow; captures photo + address in 15s.",
            "Pricing": "Anchor to 1 rescued water-loss job ($3k-$8k+). Flexible baseline: $497 setup + $99/mo per line.",
            "Setup Effort": "~48h setup on our side, zero new apps for crew.",
        })
        pricing_rec = "Baseline: $497 one-time setup + $99/mo per dispatch line (negotiable for multi-truck fleets)."
        budget_tier = "Growth ($1k-$5k LTV)"

        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT id FROM dossiers WHERE lead_id = ? LIMIT 1", (lead_id,))
            existing = cursor.fetchone()
            if existing:
                cursor.execute("""
                UPDATE dossiers
                SET company_summary = ?,
                    meeting_notes = ?,
                    pricing_recommendation = COALESCE(pricing_recommendation, ?)
                WHERE lead_id = ?
                """, (summary, f"Actions completed: {actions_str}\n\n{thread_context[:600]}", pricing_rec, lead_id))
            else:
                cursor.execute("""
                INSERT INTO dossiers (
                    lead_id, company_summary, key_pain_points, conversation_openers,
                    budget_tier, pricing_recommendation, objection_handlers, meeting_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    lead_id, summary, pain_points, openers,
                    budget_tier, pricing_rec, objection_handlers,
                    f"Actions completed: {actions_str}\n\n{thread_context[:600]}",
                ))
            conn.commit()
        finally:
            conn.close()


ae_deal_room = AEDealRoom()
