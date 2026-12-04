import asyncio
import json
import re
from typing import Dict, Any, Optional, List
from core.llm_client import llm
from database import get_connection, update_lead_status
from config import settings

PRICE_QUERY_TERMS = ("price", "pricing", "cost", "how much", "rate", "rates", "fee", "fees", "charge", "budget", "$")
OPT_OUT_PATTERNS = (
    r"\bstop\b",
    r"\bstip\b",
    r"\bstpo\b",
    r"\bunsubscribe\b",
    r"\bopt[\s-]*out\b",
    r"\bremove\s+(?:me|us|my\s+email)\b",
    r"\btake\s+(?:me|us)\s+off\b",
    r"\bdo\s+not\s+(?:email|contact|message|reach\s+out|send)\b",
    r"\bdon'?t\s+(?:email|contact|message|send)\b",
    r"\bstop\s+(?:emailing|sending|contacting|messaging)\b",
    r"\bstip\s+(?:emailing|sending|contacting|messaging)\b",
    r"\bquit\s+(?:emailing|sending|contacting)\b",
    r"\bno\s+more\s+emails?\b",
    r"\bleave\s+(?:me|us)\s+alone\b",
    r"\bnot\s+interested\b",
    r"\bno\s+thanks\b",
    r"\bno\s+thank\s+you\b",
    r"\bwrong\s+(?:person|email|company)\b",
    r"\b(?:spam|harass|harassing|harassment|fuck\s+off)\b",
)


def _extract_fresh_reply_text(raw_reply: str) -> str:
    """Strips quoted thread history ('On ... wrote:', '>') so opt-out checks inspect only the prospect's new message."""
    txt = (raw_reply or "").strip()
    txt = re.split(r"\r?\n\s*On\s+.+?wrote:\s*", txt, maxsplit=1, flags=re.IGNORECASE | re.DOTALL)[0]
    fresh_lines = [ln for ln in txt.splitlines() if not ln.strip().startswith(">")]
    return "\n".join(fresh_lines).strip()


def is_explicit_opt_out(raw_reply: str) -> bool:
    """Deterministic pre-LLM opt-out detector so 'stop' / 'unsubscribe' NEVER reaches auto-reply fallbacks."""
    fresh = _extract_fresh_reply_text(raw_reply).lower()
    if not fresh:
        return False
    return any(re.search(pat, fresh, re.IGNORECASE) for pat in OPT_OUT_PATTERNS)


VALID_PROSPECT_ACTIONS = {
    "ATTACH_DEMO_VIDEO",
    "BUILD_CUSTOM_INTAKE_MOCKUP",
    "RUN_SITE_INTAKE_AUDIT",
    "CREATE_ONEPAGER_WORKFLOW_BRIEF",
}


class ReplyAgent:
    """
    Autonomous Inbound Closing & Micro-Task Agent:
    - Analyzes prospect replies with Groq 120B + SecondBrainOS learnings + full thread memory
    - Decides autonomously WHAT TO DO vs WHAT NOT TO DO to earn a booked 15-min call
    - Executes real small tasks (25s demo video, branded 1-tap intake preview, live site intake audit, partner brief)
    - Enforces 3-rule pricing protection: never unprompted, pivot on 1st ask, flexible/negotiable baseline on repeat insistence
    - Shares Calendly link cleanly once a prospect is ready for a call, and alerts user
    """

    def __init__(self):
        self._background_tasks = set()

    def _spawn_bg(self, coro):
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def analyze_and_respond(
        self,
        lead_id: int,
        reply_text: str,
        receiving_inbox: str = "",
        message_id: str = "",
    ) -> Dict[str, Any]:
        conn = get_connection()
        cursor = conn.cursor()

        # Get lead and campaign info
        cursor.execute("""
        SELECT l.*, c.name as campaign_name, c.offer_description, c.icp_description,
               d.pricing_recommendation, d.conversation_openers
        FROM leads l
        JOIN campaigns c ON l.campaign_id = c.id
        LEFT JOIN dossiers d ON l.id = d.lead_id
        WHERE l.id = ?
        """, (lead_id,))
        row = cursor.fetchone()
        if not row:
            conn.close()
            return {"status": "lead not found"}

        lead = dict(row)

        # Resolve exact Gmail inbox that received/handled this lead + lead origin/source
        inbox_email = (receiving_inbox or "").strip()
        if not inbox_email and lead.get("assigned_account_id"):
            acc_row = cursor.execute(
                "SELECT email FROM email_accounts WHERE id = ?",
                (lead["assigned_account_id"],),
            ).fetchone()
            if acc_row:
                inbox_email = acc_row["email"]
        if not inbox_email:
            sent_acc_row = cursor.execute("""
                SELECT ea.email FROM outreach o
                JOIN email_accounts ea ON o.account_id = ea.id
                WHERE o.lead_id = ? AND o.status = 'sent'
                ORDER BY o.id DESC LIMIT 1
            """, (lead_id,)).fetchone()
            if sent_acc_row:
                inbox_email = sent_acc_row["email"]

        first_out_row = cursor.execute("""
            SELECT o.sent_at, ea.email as first_inbox
            FROM outreach o
            LEFT JOIN email_accounts ea ON o.account_id = ea.id
            WHERE o.lead_id = ? AND o.status = 'sent' AND o.sequence_step BETWEEN 1 AND 5
            ORDER BY o.sequence_step ASC, o.id ASC LIMIT 1
        """, (lead_id,)).fetchone()

        camp_label = (lead.get("campaign_name") or lead.get("icp_description") or "Autonomous Water Damage Outreach").strip()
        loc_label = (lead.get("location") or "").strip()
        source_bits = [f"{camp_label}" + (f" ({loc_label})" if loc_label else "")]
        if first_out_row and first_out_row["first_inbox"]:
            sent_day = str(first_out_row["sent_at"] or "")[:10]
            source_bits.append(f"First reached by {first_out_row['first_inbox']}" + (f" on {sent_day}" if sent_day else ""))
        lead_source = " | ".join(source_bits)

        # Load prior conversation thread + previously executed actions for multi-turn continuity
        cursor.execute("""
        SELECT sequence_step, status, body, reply_snippet, COALESCE(action_taken, '') as action_taken
        FROM outreach
        WHERE lead_id = ? AND status IN ('sent', 'replied')
        ORDER BY id ASC
        """, (lead_id,))
        history_rows = cursor.fetchall()
        conn.close()

        prior_price_asks = 0
        prior_actions_taken = set()
        thread_lines = []
        for h in history_rows:
            snippet = (h["reply_snippet"] or "").strip()
            sent_body = (h["body"] or "").strip()
            act_str = (h["action_taken"] or "").strip()
            if act_str:
                for tok in act_str.split(","):
                    t = tok.strip()
                    if t and t != "NONE":
                        prior_actions_taken.add(t)
            if h["status"] == "replied" and snippet:
                if any(term in snippet.lower() for term in PRICE_QUERY_TERMS):
                    prior_price_asks += 1
                thread_lines.append(f"- Prospect previously wrote: {snippet[:350]}")
                if sent_body:
                    note = f" [Actions completed: {act_str}]" if act_str and act_str != "NONE" else ""
                    thread_lines.append(f"- You previously replied{note}: {sent_body[:350]}")
            elif h["sequence_step"] in (1, 2, 3, 4, 5) and sent_body:
                thread_lines.append(f"- Cold Touch {h['sequence_step']} sent: {sent_body[:280]}")

        current_asks_price = any(term in (reply_text or "").lower() for term in PRICE_QUERY_TERMS)
        if not current_asks_price:
            pricing_stage = "NOT_ASKED"
        elif prior_price_asks == 0:
            pricing_stage = "FIRST_TIME_ASK"
        else:
            pricing_stage = "INSISTING_REPEAT_ASK"

        raw_offer = lead.get("offer_description") or "24/7 Revenue Rescue: Missed-Call & Emergency Intake"
        safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", raw_offer).strip() if pricing_stage != "INSISTING_REPEAT_ASK" else raw_offer
        thread_context = "\n".join(thread_lines[-8:]) if thread_lines else "First inbound reply after cold outreach."

        cal_link = settings.CALCOM_LINK
        stripe_link = getattr(settings, "STRIPE_PAYMENT_LINK", "") or ""
        stripe_note = f"\nCHECKOUT / ONBOARDING LINK (ONLY include when intent == ASYNC_DEAL_READY and they are ready to pay/activate now): {stripe_link}\n" if stripe_link else ""
        from core.feedback_loop import second_brain
        from core.ae_deal_room import ae_deal_room
        brain_heuristics = second_brain.get_second_brain_heuristics()
        objection_playbook = ae_deal_room.get_objection_playbook(reply_text)

        if pricing_stage == "FIRST_TIME_ASK":
            pricing_guidance = (
                "PRICING STAGE = FIRST_TIME_ASK (STRICT DO-NOT-QUOTE RULE):\n"
                "- Do NOT state ANY dollar numbers (NEVER write $497, $99, or exact prices) in your first reply to a price question!\n"
                "- First answer any operational/technical question clearly in plain text.\n"
                "- Then explain naturally that pricing depends on their dispatch lines and call volume (built to pay for itself after one rescued water loss job), and say you'd rather walk through exact numbers live on a brief 15-min call once you know their workflow (do NOT paste the raw calendar URL uninvited yet unless they explicitly ask for a call/link)."
            )
        elif pricing_stage == "INSISTING_REPEAT_ASK":
            pricing_guidance = (
                "PRICING STAGE = INSISTING_REPEAT_ASK (Prospect asked/insisted on price before and is pushing again):\n"
                "- Judge their tone cleanly from THREAD HISTORY and share our flexible baseline: $497 one-time setup + $99/month per dispatch line, no long-term lock-in.\n"
                "- Explicitly mention that pricing is flexible and negotiable based on their dispatch needs and truck volume.\n"
                "- Still keep it helpful and zero-pressure without stuffing {cal_link} unless intent is MEETING_READY."
            )
        else:
            pricing_guidance = (
                "PRICING STAGE = NOT_ASKED:\n"
                "- Prospect did NOT ask about cost. NEVER mention money, fees, setup cost, or pricing at all unless intent is ASYNC_DEAL_READY (ready to buy over email now, baseline $497 one-time setup + $99/mo negotiable)."
            )

        already_done_str = ", ".join(sorted(prior_actions_taken)) if prior_actions_taken else "None yet"

        prompt = f"""
You are writing a personal plain-text reply as Ansh, a practical software builder speaking directly with a US water damage restoration business owner.

OUR SERVICE / OFFER:
{safe_offer}

EXACT PRODUCT FACTS (never invent features):
- Runs quietly behind your existing business phone number (zero new numbers for homeowners, zero new apps for your crew).
- When a call goes unanswered after hours or while crews are busy, it sends one short natural text in ~15 seconds so the caller replies with their address and a damage photo, forwarding straight to your on-call phone or email.
- Setup takes ~48 hours on our side around your existing call forwarding.

{pricing_guidance}

{f"AE OBJECTION COUNTER-PLAYBOOK:\n{objection_playbook}\n\n" if objection_playbook else ""}{f"ADAPTED LEARNINGS FROM PAST REPLIES:\n{brain_heuristics}\n" if brain_heuristics else ""}THREAD HISTORY (PRIOR MESSAGES FOR THIS LEAD):
{thread_context}
RESOURCES ALREADY SENT PREVIOUSLY TO THIS LEAD (Do NOT repeat these): {already_done_str}

PROSPECT:
- Company: {lead.get('company_name')}
- Website: {lead.get('website')}
- Location: {lead.get('location', 'USA')}

INCOMING PROSPECT REPLY (CURRENT MESSAGE):
"{reply_text}"

CALENDAR BOOKING LINK (ONLY include when intent is MEETING_READY):
{cal_link}
{stripe_note}

AUTONOMOUS RESOURCES & SMALL TASKS YOU CAN EXECUTE BEFORE REPLYING:
Choose up to 2 from this exact list ONLY when executing them removes friction or helps convert the prospect to a 15-min meeting:
- "ATTACH_DEMO_VIDEO": Shares our short 25-second real walkthrough clip showing the missed call -> 15s SMS -> homeowner photo -> tap-to-call tech alert flow. (DO when they ask to "see it", ask for a demo/video, or are skeptical how homeowners experience it.)
- "BUILD_CUSTOM_INTAKE_MOCKUP": Generates an interactive HTML 1-tap photo intake preview customized with {lead.get('company_name')}'s own name, city, and dispatch details. (DO when they want an example for their shop, ask what homeowners see, or need visual proof to get on a call.)
- "RUN_SITE_INTAKE_AUDIT": Inspects {lead.get('website') or 'their site'} live right now for after-hours/mobile intake friction and generates a factual workflow check. (DO ONLY when they ask how it fits their website, claim their current site/form handles everything, or ask you to look at their page.)
- "CREATE_ONEPAGER_WORKFLOW_BRIEF": Generates a clean, partner-forwardable 1-page written overview of the 48-hour setup. (DO when they ask for info to review or share with a business partner/ops manager.)
- "NONE": Pure text conversation is best. (DO for simple factual questions, OOO, UNSUBSCRIBE, or straightforward "send me your calendar link" MEETING_READY replies.)

WHAT NOT TO DO (STRICT RULES):
1. NEVER promise an attachment, audit, or video in the text unless you put that action in "chosen_actions" (if needed, the system runs the task first and gives you verified notes before sending).
2. NEVER pick tasks from RESOURCES ALREADY SENT PREVIOUSLY.
3. NEVER attach resources on UNSUBSCRIBE, OUT_OF_OFFICE, or uninterested rejections.
4. NEVER paste {cal_link} unless intent is MEETING_READY! Guide interested prospects naturally toward a brief 15-min walk-through once they've seen what they asked for, without being pushy.
5. SENDER IDENTITY & SIGN-OFF RULES:
   - Do NOT include canned sign-offs like 'Warm regards, Ansh', 'Best, Ansh', or '- Ansh'. Our accounts belong to different domain inboxes; ending cleanly without a signature is best.
   - However, if the prospect explicitly asks for your name or who they are speaking with (e.g., 'Who is this?', 'What is your name?'), naturally identify yourself: "I'm Ansh with the intake team" in your reply body.
6. SEAMLESS DISCOVERY BRIDGE (AARON SHEPHERD 4,000-CALL FRAMEWORK):
   - When a prospect replies affirmatively to our low-friction offer (e.g., 'Yes', 'Sure', 'What is this?', 'Tell me more', 'Interested'), NEVER do a bait-and-switch.
   - Explain in 2 plain sentences how missed callers get one quick text from the shop's own line without changing anything for the crew.
   - Offer to trigger a quick test text to their phone or walk through it in 10 minutes, and share the calendar link only if they want a call.

TASK:
1. Classify intent: "ASYNC_DEAL_READY", "MEETING_READY", "QUESTION", "OBJECTION", "OUT_OF_OFFICE", or "UNSUBSCRIBE".
2. Set "is_hot_lead" (True if ASYNC_DEAL_READY, MEETING_READY, strong curiosity, or resource request).
3. Select "chosen_actions": list of action names from above (or ["NONE"]).
4. Draft "recommended_response" in 2-4 crisp human sentences (max 70 words unless multi-part technical question; "" for OUT_OF_OFFICE). Write naturally like a real founder typing in Gmail — NEVER sound like an AI assistant or use canned phrasing ("I hear you—", "intake log", "capture flow", "before they dial the next company on Google", or excessive em-dashes). Remember:
   - Strict PRICING STAGE rules above (zero dollar figures on FIRST_TIME_ASK / NOT_ASKED!).
   - Do not repeat features already explained in THREAD HISTORY.
   - Do NOT append '- Ansh' or formal sign-offs.
   - If they specifically asked for your name, mention "I'm Ansh with the intake team".
   - If you requested tasks in "chosen_actions", keep this initial draft clean; if tasks produce live findings/files, you will refine the draft with exact verified details right after they run.

Return a JSON object with keys:
"intent", "is_hot_lead", "chosen_actions", "recommended_response", "reasoning"
"""

        system_prompt = "You are an autonomous, helpful B2B GTM closer. Decide which small task (if any) will earn trust and guide the prospect to a 15-min meeting, enforce strict no-first-ask pricing rules, and never shove calendar links uninvited."

        # Deterministic Pre-LLM Opt-Out Shield: never send AI/fallback replies to 'stop' / 'unsubscribe'
        if is_explicit_opt_out(reply_text):
            analysis = {
                "intent": "UNSUBSCRIBE",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": "",
                "reasoning": "Deterministic opt-out phrase detected in prospect reply.",
            }
        else:
            analysis = await llm.generate_json(prompt, system_prompt)

        # If LLM failed or returned unparsed/mock output, NEVER auto-send canned fallback copy!
        llm_failed = (
            not isinstance(analysis, dict)
            or "raw_response" in analysis
            or not analysis.get("intent")
        )
        if llm_failed:
            intent = "NEEDS_HUMAN_REVIEW"
            is_hot = True
            analysis = {
                "intent": "NEEDS_HUMAN_REVIEW",
                "is_hot_lead": True,
                "chosen_actions": ["NONE"],
                "recommended_response": "",
                "reasoning": "LLM unavailable or unparsed; holding automated reply for human review.",
            }
        else:
            intent = str(analysis.get("intent", "QUESTION")).upper()
            is_hot = bool(analysis.get("is_hot_lead", False)) or intent in ("MEETING_READY", "ASYNC_DEAL_READY")

        raw_actions = analysis.get("chosen_actions") or []
        if isinstance(raw_actions, str):
            raw_actions = [raw_actions]

        # Enforce hard safety & deduplication rules on actions
        if intent in ("UNSUBSCRIBE", "OUT_OF_OFFICE"):
            valid_actions: List[str] = []
        else:
            valid_actions = []
            for act in raw_actions:
                a_clean = str(act).strip().upper()
                if a_clean in VALID_PROSPECT_ACTIONS and a_clean not in prior_actions_taken and a_clean not in valid_actions:
                    valid_actions.append(a_clean)
                if len(valid_actions) >= 2:
                    break

        executed_actions: List[str] = []
        attachments: List[Dict[str, Any]] = []
        action_notes: List[str] = []

        if valid_actions:
            from core.prospect_actions import prospect_actions
            allow_asset_pricing = (pricing_stage == "INSISTING_REPEAT_ASK") or (intent == "ASYNC_DEAL_READY")
            act_res = await prospect_actions.execute_actions(
                valid_actions,
                lead=lead,
                include_pricing=allow_asset_pricing,
                max_actions=2,
            )
            executed_actions = act_res.get("executed_actions", [])
            action_notes = act_res.get("notes", [])
            attachments = act_res.get("attachments", [])

        response_draft = analysis.get("recommended_response")

        # Grounded second-pass rewrite ONLY when small tasks ran (so email accurately cites live findings & exact attachments)
        if executed_actions or action_notes:
            notes_block = "\n".join(f"- {n}" for n in action_notes)
            compose_prompt = f"""
You just executed small helpful tasks for this prospect before replying. Now write the final plain-text email response to send in the exact Gmail thread.

PROSPECT: {lead.get('company_name')} ({lead.get('location', 'USA')})
INTENT: {intent}
INCOMING REPLY: "{reply_text}"
THREAD HISTORY:
{thread_context}

VERIFIED COMPLETED ACTIONS & RESULTS (Quote ONLY facts/links/attachments below—NEVER invent anything else):
{notes_block}

{pricing_guidance}
CALENDAR LINK (ONLY include if intent == MEETING_READY): {cal_link}

RULES:
- Answer concisely in plain founder voice (2-4 sentences, max 70 words unless answering detailed technical questions). NEVER use "I hear you—", "intake log", "capture flow", or semicolons.
- If and only if the prospect explicitly asks for your name or who they are speaking with (e.g. 'Who is this?', 'What is your name?'), naturally mention you are Ansh with the intake team.
- Do NOT add sign-offs like 'Warm regards, Ansh', 'Best, Ansh', or '- Ansh'. End naturally on your thought or conversational question.
- Reference the verified resources/findings naturally and bridge smoothly toward a brief 15-min call once they've reviewed it (ONLY paste {cal_link} if intent is MEETING_READY).
- Enforce PRICING STAGE strictly (write ZERO dollar figures on FIRST_TIME_ASK or NOT_ASKED unless ASYNC_DEAL_READY).
- NEVER re-explain features already stated in THREAD HISTORY.

Return JSON: {{"recommended_response": string}}
"""
            try:
                composed = await llm.generate_json(compose_prompt, system_prompt)
                if isinstance(composed, dict) and composed.get("recommended_response"):
                    response_draft = composed["recommended_response"]
            except Exception as e:
                print(f"[ReplyAgent] Grounded compose fallback: {e}")

        pricing_fallback_para = (
            "Pricing depends on your dispatch lines and call volume—happy to walk through exact numbers together on a quick call once I know how you route overflow.\n\n"
            if pricing_stage == "FIRST_TIME_ASK"
            else ""
        )
        fallback_draft = (
            f"Thanks for writing back. It sits quietly behind your existing business number so when an emergency call goes unanswered, "
            f"the homeowner gets one short text to share their address and a quick photo straight to your cell.\n\n"
            f"{pricing_fallback_para}"
            f"How are calls routed when nobody can pick up right away?"
        )
        if intent in ("OUT_OF_OFFICE", "UNSUBSCRIBE", "NEEDS_HUMAN_REVIEW"):
            response_draft = ""
        elif not response_draft:
            response_draft = fallback_draft
        elif (
            pricing_stage in ("FIRST_TIME_ASK", "NOT_ASKED")
            and intent in ("QUESTION", "OBJECTION")
            and ("$497" in response_draft or "$99" in response_draft)
        ):
            response_draft = fallback_draft

        if response_draft and intent not in ("OUT_OF_OFFICE", "UNSUBSCRIBE", "NEEDS_HUMAN_REVIEW"):
            raw_dm = (lead.get("decision_maker") or "").strip()
            dm_first = ""
            if raw_dm and raw_dm.lower() not in ("owner", "team", "owner / dispatch", "dispatch", "manager", "unknown"):
                dm_first = raw_dm.split()[0].strip(",.")
            greeting_name = dm_first or "there"
            for pat in (
                r"\[First Name\]",
                r"\{first_name\}",
                r"<First Name>",
                r"\[Name\]",
                r"\{name\}",
            ):
                response_draft = re.sub(pat, greeting_name, response_draft, flags=re.IGNORECASE)
            response_draft = re.sub(
                r"\[Company(?: Name)?\]|\{company(?:_name)?\}",
                lead.get("company_name") or "your team",
                response_draft,
                flags=re.IGNORECASE,
            )
            response_draft = re.sub(
                r"\[Your Name\]|\{sender_name\}",
                "",
                response_draft,
                flags=re.IGNORECASE,
            )
            # Remove any trailing sign-offs to keep cross-domain email consistency
            response_draft = re.sub(
                r'(?i)\n*(warm\s+regards|best\s+regards|best|sincerely|cheers|thanks)[\s,]*(-?\s*ansh)?\s*$',
                '',
                response_draft
            ).strip()
            response_draft = re.sub(r'(?i)\n*-\s*ansh\s*$', '', response_draft).strip()

            # Common-Sense Pre-Send Critic Gate: catches tone-deaf, repetitive, or nonsensical replies before sending
            if response_draft:
                try:
                    critic_prompt = (
                        f"PROSPECT'S LAST MESSAGE:\n\"{_extract_fresh_reply_text(reply_text)[:500]}\"\n\n"
                        f"OUR PROPOSED REPLY:\n\"{response_draft[:700]}\"\n\n"
                        "Put yourself in the prospect's shoes with sharp human common sense.\n"
                        "Should we send this reply? Set send_ok=false if the prospect seems annoyed, uninterested, confused, "
                        "told us to stop, or if our reply ignores what they actually said or sounds robotic/repetitive.\n"
                        'Return ONLY JSON: {"send_ok": true/false, "reason": "short reason", "better_reply": "optional improved text or empty"}'
                    )
                    critic = await llm.generate_json(
                        critic_prompt,
                        "You are a strict human communications director. Never let a tone-deaf or annoying email be sent.",
                    )
                    if isinstance(critic, dict) and "send_ok" in critic:
                        if not critic.get("send_ok"):
                            better = str(critic.get("better_reply") or "").strip()
                            if better and len(better.split()) >= 8 and not is_explicit_opt_out(reply_text):
                                response_draft = better
                            else:
                                print(f"[ReplyAgent] 🧠 Common-Sense Gate blocked reply: {critic.get('reason')}")
                                intent = "NEEDS_HUMAN_REVIEW"
                                response_draft = ""
                                attachments = []
                except Exception:
                    pass

        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Immediately cancel all future automated sequence drafts for this lead!
            cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))

            # Update lead status based on intent
            if intent == "UNSUBSCRIBE":
                cursor.execute("UPDATE leads SET status = 'unsubscribed' WHERE id = ?", (lead_id,))
                from database import add_to_suppression_list
                add_to_suppression_list(lead.get("email", ""), reason="prospect_unsubscribed", conn=conn)
            elif intent == "OUT_OF_OFFICE":
                cursor.execute("UPDATE leads SET status = 'out_of_office' WHERE id = ?", (lead_id,))
            elif intent == "ASYNC_DEAL_READY":
                cursor.execute("UPDATE leads SET status = 'hot_deal_in_progress' WHERE id = ?", (lead_id,))
            elif intent == "MEETING_READY":
                cursor.execute("UPDATE leads SET status = 'meeting_booked' WHERE id = ?", (lead_id,))
            else:
                cursor.execute("UPDATE leads SET status = 'replied' WHERE id = ?", (lead_id,))

            action_str = ",".join(executed_actions) if executed_actions else "NONE"

            # Save incoming reply snippet, drafted response, and executed action telemetry
            cursor.execute("""
            INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, reply_snippet, action_taken)
            VALUES (?, 'email', 'Re: Reply Received', ?, 99, 'replied', ?, ?)
            """, (lead_id, response_draft, reply_text, action_str))
            outreach_row_id = cursor.lastrowid

            conn.commit()
        finally:
            conn.close()

        if is_hot or intent in ("MEETING_READY", "ASYNC_DEAL_READY"):
            try:
                ae_deal_room.ensure_pre_call_deal_brief(
                    lead=lead,
                    intent=intent,
                    reply_text=reply_text,
                    thread_context=thread_context,
                    actions_taken=executed_actions,
                )
            except Exception as deal_err:
                print(f"[ReplyAgent] AE Deal Brief notice: {deal_err}")

        conv_summary = ""
        if is_hot and (intent in ("MEETING_READY", "ASYNC_DEAL_READY") or len(thread_lines) >= 2):
            summary_steps = list(thread_lines[-6:])
            act_note = f" | Actions: {', '.join(executed_actions)}" if executed_actions else ""
            summary_steps.append(f"- Latest Prospect ({intent}): {(reply_text or '').strip()[:220]}")
            summary_steps.append(f"- Final Response{act_note}: {(response_draft or '').strip()[:220]}")
            conv_summary = "\n".join(summary_steps)

        should_auto_send = bool(
            getattr(settings, "AUTO_REPLY_ENABLED", True)
            and response_draft
            and intent not in ("UNSUBSCRIBE", "OUT_OF_OFFICE")
        )

        # Autonomous Auto-Reply Dispatch first, then Telegram alert confirming sent status (Zero Permission Needed)
        if should_auto_send:
            alert_ctx = None
            if is_hot:
                alert_ctx = {
                    "company_name": lead.get("company_name", "Prospective Client"),
                    "prospect_email": lead.get("email", ""),
                    "intent": intent,
                    "prospect_reply": reply_text,
                    "recommended_reply": response_draft,
                    "website": lead.get("website", ""),
                    "inbox_email": inbox_email,
                    "lead_source": lead_source,
                    "conversation_summary": conv_summary,
                    "actions_taken": executed_actions,
                    "dedup_key": message_id,
                }
            self._spawn_bg(
                self._auto_dispatch_reply(
                    lead,
                    response_draft,
                    attachments=attachments,
                    outreach_row_id=outreach_row_id,
                    hot_alert_ctx=alert_ctx,
                )
            )
        elif is_hot:
            from core.notifier import notifier
            self._spawn_bg(notifier.dispatch_hot_lead_alert(
                company_name=lead.get("company_name", "Prospective Client"),
                prospect_email=lead.get("email", ""),
                intent=intent,
                prospect_reply=reply_text,
                recommended_reply=response_draft,
                website=lead.get("website", ""),
                inbox_email=inbox_email,
                lead_source=lead_source,
                conversation_summary=conv_summary,
                actions_taken=executed_actions,
                dedup_key=message_id,
                auto_replied=False,
            ))

        return {
            "intent": intent,
            "is_hot_lead": is_hot,
            "inbox_email": inbox_email,
            "lead_source": lead_source,
            "executed_actions": executed_actions,
            "attachments": [a["filename"] for a in attachments],
            "response_draft": response_draft,
            "recommended_response": response_draft,
            "lead_name": lead.get("company_name"),
            "lead_email": lead.get("email")
        }

    def _resolve_reply_thread_context(self, lead: Dict[str, Any]):
        """Looks up the lead's latest sent outbound email so replies stay inside the exact Gmail thread."""
        account_id = lead.get("assigned_account_id")
        lead_id = lead.get("id")
        orig_subject = None
        orig_msg_id = None

        if lead_id is not None:
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT subject, message_id, account_id
                FROM outreach
                WHERE lead_id = ? AND status = 'sent' AND subject IS NOT NULL AND subject != ''
                ORDER BY sequence_step DESC, sent_at DESC, id DESC
                LIMIT 1
            """, (lead_id,))
            orig = cursor.fetchone()
            conn.close()
            if orig:
                orig_subject = orig["subject"]
                orig_msg_id = orig["message_id"]
                if not account_id and orig["account_id"]:
                    account_id = orig["account_id"]

        if orig_subject:
            subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"
        else:
            company = lead.get("company_name") or lead.get("location") or "your team"
            subject = f"Re: quick question for {company}"

        return subject, orig_msg_id, account_id

    async def _auto_dispatch_reply(
        self,
        lead: Dict[str, Any],
        reply_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        outreach_row_id: Optional[int] = None,
        hot_alert_ctx: Optional[Dict[str, Any]] = None,
    ):
        """Autonomously dispatches the drafted response + created resources via the exact Gmail thread, then notifies."""
        res: Dict[str, Any] = {"success": False, "error": "Unknown error"}
        try:
            from core.safe_mailer import safe_mailer
            to_email = lead.get("email")
            subject, orig_msg_id, account_id = self._resolve_reply_thread_context(lead)

            # Brief human stagger (12s) before sending autonomously so it feels natural
            await asyncio.sleep(12)
            res = await safe_mailer.send_plain_email(
                to_email=to_email,
                subject=subject,
                body=reply_body,
                in_reply_to=orig_msg_id,
                preferred_account_id=account_id,
                attachments=attachments,
                is_reply=True,
            )
            if res.get("success") and outreach_row_id:
                try:
                    conn = get_connection()
                    conn.execute(
                        """
                        UPDATE outreach
                        SET account_id = COALESCE(account_id, ?),
                            subject = ?,
                            message_id = ?,
                            sent_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (res.get("account_id") or account_id, subject, res.get("message_id"), outreach_row_id),
                    )
                    conn.commit()
                    conn.close()
                except Exception as db_err:
                    print(f"[ReplyAgent] Outreach telemetry update notice: {db_err}")
            print(f"[ReplyAgent] 🚀 Autonomous reply dispatched to {to_email} (Account ID: {res.get('account_id') or account_id}, Attachments: {len(attachments or [])}, Result: {res.get('success')})")
        except Exception as e:
            res = {"success": False, "error": str(e)}
            print(f"[ReplyAgent] Auto-dispatch error: {e}")

        if hot_alert_ctx:
            try:
                from core.notifier import notifier
                ctx = dict(hot_alert_ctx)
                if res.get("account_used") and not ctx.get("inbox_email"):
                    ctx["inbox_email"] = res["account_used"]
                await notifier.dispatch_hot_lead_alert(
                    **ctx,
                    auto_replied=bool(res.get("success")),
                    auto_reply_error="" if res.get("success") else str(res.get("error") or "SMTP dispatch failed"),
                )
            except Exception as notify_err:
                print(f"[ReplyAgent] Post-dispatch notify error: {notify_err}")

reply_agent = ReplyAgent()
