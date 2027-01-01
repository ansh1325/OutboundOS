import asyncio
import email.utils
import json
import re
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List
from core.llm_client import llm, llm_priority
from database import get_connection
from config import BASE_DIR, settings

PRICE_QUERY_TERMS = ("price", "pricing", "cost", "how much", "rate", "rates", "fee", "fees", "charge", "budget", "$")
MONEY_OR_PURCHASE_PATTERNS = (
    r"\b(?:ready\s+to\s+pay|how\s+(?:do|can)\s+(?:we|i)\s+pay|want\s+to\s+pay)\b",
    r"\b(?:send|share)\s+(?:me\s+|us\s+)?(?:the\s+)?(?:invoice|payment\s+link|checkout\s+link|billing\s+link|contract|w-?9)\b",
    r"\b(?:buy\s+(?:now|it|this|the\s+plan|a\s+license)|purchase\s+(?:now|it|this|a\s+plan)|upgrade\s+to\s+(?:a\s+)?paid)\b",
    r"\b(?:paid\s+plan|credit\s+card|ach\s+transfer|wire\s+transfer|stripe\s+link|paypal\s+(?:link|email|account))\b",
    r"\b(?:billing\s+(?:info|details|email)|po\s+number|annual\s+(?:discount|contract)|custom\s+quote|volume\s+pricing|enterprise\s+pricing|negotiate)\b",
    r"\b(?:refund|chargeback|cancel\s+and\s+refund|legal\s+agreement|msa|nda)\b",
)


def is_money_or_purchase_inquiry(fresh_reply: str, *, intent: str = "", pricing_stage: str = "NOT_ASKED") -> bool:
    """Returns True strictly when money, paid purchase, checkout/billing, contract, or price negotiation is involved."""
    txt = (fresh_reply or "").strip()
    low = txt.lower()
    if any(re.search(pat, low, re.IGNORECASE) for pat in MONEY_OR_PURCHASE_PATTERNS):
        return True
    is_pure_free_trial = bool(
        re.search(r"\b(?:free\s+trial|try\s+(?:it\s+)?free|free\s+pilot|trial\s+link|sign\s*up\s+for\s+free|start\s+(?:the\s+)?trial)\b", low)
    ) and not any(tok in low for tok in ("after trial", "pay ", "paid", "invoice", "purchase", "buy ", "checkout", "stripe", "paypal", "credit card", "contract", "upgrade"))
    if is_pure_free_trial:
        return False
    if pricing_stage == "INSISTING_REPEAT_ASK" and any(t in low for t in PRICE_QUERY_TERMS):
        return True
    if intent == "ASYNC_DEAL_READY" and any(tok in low for tok in ("pay", "purchase", "buy", "invoice", "checkout", "billing", "card", "stripe", "paypal", "subscribe", "paid plan")):
        return True
    return False
OPT_OUT_PATTERNS = (
    r"^\s*(?:stop|stip|stpo)[.!,\s]*$",
    r"\bplease\s+(?:stop|stip|stpo)\b",
    r"\bunsubscribe\b",
    r"\bopt[\s-]*out\b",
    r"\bremove\s+(?:me|us|my\s+email)\b",
    r"\btake\s+(?:me|us)\s+off\b",
    r"\btake\s+off\s+(?:your\s+)?list\b",
    r"\bdo\s+not\s+(?:email|contact|message|reach\s+out|send)\b",
    r"\bdon'?t\s+(?:email|contact|message|send)\b",
    r"\bstop\s+(?:emailing|sending|contacting|messaging|writing|bothering|reaching\s+out|these|this)\b",
    r"\bstip\s+(?:emailing|sending|contacting|messaging)\b",
    r"\bquit\s+(?:emailing|sending|contacting)\b",
    r"\bno\s+more\s+emails?\b",
    r"\bleave\s+(?:me|us)\s+alone\b",
    r"\bnot\s+interested\b",
    r"\bno\s+thanks\b",
    r"\bno\s+thank\s+you\b",
    r"\bevident\s+to\s+us\s+that\s+you\s+are\s+an\s+automated\b",
    r"\bautomated\s+ai\s+response\b",
    r"\b(?:spam|harass|harassing|harassment|fuck\s+off)\b",
)

WRONG_PERSON_PATTERNS = (
    r"\bwrong\s+(?:person|email|company|number|shop|business)\b",
    r"\bdid(?:n'?t|\s+not)\s+do\s+a\s+job\b",
    r"\bnot\s+(?:with|at)\s+that\s+company\b",
    r"\bwe\s+don'?t\s+do\s+(?:water\s+damage|restoration|flood)\b",
    r"\byou\s+(?:have|got)\s+the\s+wrong\b",
)

POLITE_DECLINE_PATTERNS = (
    r"^\s*(?:no|no\.|nope|nah|pass|no\s+need|not\s+now|not\s+right\s+now|not\s+at\s+this\s+time|no\s+interest|we'?re\s+good|i'?m\s+good|good\s+thanks)[.!,\s]*$",
    r"\ban\s+actual\s+person\s+answers\b",
    r"\bwe\s+answer\s+(?:every|all)\s+(?:call|calls|phone)\b",
    r"\blive\s+person\s+answers\b",
    r"\bwe(?:'?re|\s+are)\s+all\s+set\b",
    r"\ball\s+set\s+(?:for\s+now|here|thanks)\b",
    r"\bhappy\s+with\s+(?:our\s+current|who\s+we\s+use|what\s+we\s+have)\b",
    r"\bnot\s+looking\s+(?:for|to\s+(?:switch|add|change|explore))\b",
    r"\bgood\s+for\s+now\b",
    r"\balready\s+covered\b",
    r"\bdon'?t\s+need\s+(?:this|any|help)\b",
    r"\bno\s+need\s+right\s+now\b",
    r"\bfile\s+is\s+(?:now\s+)?closed\b",
    r"\bclosed\s+on\s+our\s+end\b",
    r"\bkeep\s+(?:that|this|you|it)\s+in\s+mind\b",
    r"\bshould\s+any(?:\s+further)?\s+questions?\s+arise\b",
    r"\bif\s+anything\s+(?:further\s+)?arises\b",
    r"\b(?:have\s+)?received\s+your\s+(?:note|email|message|update)\b",
    r"\bgot\s+your\s+(?:note|email|message|update)\b",
    r"\bnothing\s+further\s+(?:is\s+)?needed\b",
)

POST_CLOSE_PASSIVE_PATTERNS = (
    r"^\s*(?:thanks|thank\s+you|noted|got\s+it|will\s+do|appreciated?|sounds\s+good|ok|okay)[.!,\s]*$",
    r"\b(?:thank\s+you|thanks)\s+for\s+the\s+update\b",
    r"\bappreciate\s+the\s+update\b",
    r"\blet\s+us\s+know\s+if\s+anything\s+further\b",
)

HELPDESK_SENDER_DOMAINS = (
    "zendesk.com",
    "freshdesk.com",
    "helpscout.net",
    "intercom-mail.com",
    "zohodesk.com",
    "kayako.com",
    "atlassian.net",
)

HELPDESK_AUTO_ACK_PATTERNS = (
    r"please\s+type\s+your\s+reply\s+above\s+this\s+line",
    r"\byour\s+request\s*\(\s*#?\d+\s*\)\s+has\s+been\s+received\b",
    r"\bbeing\s+reviewed\s+by\s+our\s+support\s+(?:staff|team)\b",
    r"\bticket\s*(?:id|#|number)\s*[:#]?\s*\d{3,}.*\b(?:received|created|logged|submitted|open)\b",
    r"\bthis\s+email\s+is\s+a\s+service\s+from\b.*\b(?:zendesk|delivered\s+by)\b",
    r"\b(?:do\s+not|please\s+don'?t)\s+reply\s+to\s+this\s+(?:automated|system)\s+(?:message|email|notification)\b",
    r"\bthank\s+you\s+for\s+(?:contacting|reaching\s+out\s+to|submitting)\b.{0,120}\b(?:team\s+member|representative|shortly|asap|received\s+your)\b",
    r"\bthis\s+is\s+an\s+automated\s+(?:response|confirmation|message|email|reply)\b",
    r"\bwe\s+(?:have\s+)?received\s+your\s+(?:contact\s+form|web\s+form|inquiry|submission|message)\b",
)

AUTO_FORM_ACK_SUBJECT_PATTERNS = (
    r"^\s*(?:re:\s*)?message\s+from\b",
    r"\bcontact\s+form\s+(?:submission|confirmation|receipt|auto-?reply)\b",
    r"\b(?:thank\s+you\s+for\s+contacting|we\s+received\s+your\s+(?:inquiry|message))\b",
    r"\bauto(?:matic|mated)?\s*(?:response|reply|confirmation)\b",
)

OUT_OF_OFFICE_PATTERNS = (
    r"\bi\s+am\s+(?:currently\s+)?(?:out\s+of\s+(?:the\s+)?office|away\s+from\s+(?:the\s+)?office|on\s+(?:vacation|pto|leave|maternity|paternity)|traveling\s+for\s+business)\b",
    r"\breturning\s+to\s+(?:the\s+)?office\s+on\b",
    r"\blimited\s+access\s+to\s+e-?mails?\b",
    r"\b(?:automatic|auto)[-\s]?reply\s*[:\-]\s*(?:out\s+of\s+office|away|vacation)\b",
    r"^\s*(?:auto(?:matic)?\s+reply|out\s+of\s+(?:the\s+)?office)\b",
)

AI_CLICHE_PATTERNS = (
    "i hear you—",
    "i hear you--",
    "tiny friction point",
    "smooth out",
    "capture flow",
    "intake log",
    "solid approach",
    "solid process",
    "before they dial the next",
    "dial the next shop on google",
    "walking out the door",
    "i'd love to",
    "i’d love to",
    "delighted",
    "streamline",
    "effective approach",
    "current workflow",
    "helps me understand",
    "anything else you'd like to discuss",
)


def _extract_fresh_reply_text(raw_reply: str) -> str:
    """Strips quoted thread history ('On ... wrote:', Outlook separators, '>') to inspect only the prospect's new message."""
    txt = (raw_reply or "").strip()
    txt = re.split(
        r"\r?\n\s*(?:On\s+.+?wrote:|----+\s*On\s+.+?wrote\s*----+|_{3,}\s*\r?\n\s*From:|From:\s+.+?\r?\nSent:)",
        txt,
        maxsplit=1,
        flags=re.IGNORECASE | re.DOTALL,
    )[0]
    fresh_lines = [ln for ln in txt.splitlines() if not ln.strip().startswith(">")]
    return "\n".join(fresh_lines).strip()


def _matches_any(patterns: tuple, text: str) -> bool:
    if not text:
        return False
    return any(re.search(pat, text, re.IGNORECASE) for pat in patterns)


def is_explicit_opt_out(raw_reply: str) -> bool:
    """Deterministic pre-LLM opt-out detector so 'stop' / 'unsubscribe' NEVER reaches auto-reply fallbacks."""
    fresh = _extract_fresh_reply_text(raw_reply).lower()
    return _matches_any(OPT_OUT_PATTERNS, fresh)


def is_wrong_recipient_reply(raw_reply: str) -> bool:
    fresh = _extract_fresh_reply_text(raw_reply).lower()
    return _matches_any(WRONG_PERSON_PATTERNS, fresh)


def is_polite_decline_reply(raw_reply: str) -> bool:
    fresh = _extract_fresh_reply_text(raw_reply).lower()
    if "?" in fresh and re.search(r"\b(?:are\s+we|do\s+we|would|how|can|what)\b", fresh):
        return False
    return _matches_any(POLITE_DECLINE_PATTERNS, fresh)


def is_helpdesk_auto_ack(raw_reply: str, from_email: str = "", subject: str = "") -> bool:
    """Detects automated helpdesk/ticketing receipts and contact-form auto-responders ('Message From ...') so they never create fake hot leads."""
    from_low = (from_email or "").strip().lower()
    dom = from_low.split("@", 1)[1] if "@" in from_low else ""
    subj_low = (subject or "").strip().lower()
    body_low = (raw_reply or "").strip().lower()
    fresh_low = _extract_fresh_reply_text(raw_reply or "").strip().lower()
    combined = f"{subj_low}\n{body_low}"
    if any(re.search(pat, combined, re.IGNORECASE | re.DOTALL) for pat in HELPDESK_AUTO_ACK_PATTERNS):
        return True
    # Automated contact-form receipt with "Message From ..." subject and empty or boilerplate body
    if any(re.search(pat, subj_low, re.IGNORECASE) for pat in AUTO_FORM_ACK_SUBJECT_PATTERNS):
        if len(fresh_low) < 12 or any(tok in fresh_low for tok in ("received", "thank you for contacting", "get back to you", "auto", "submitted")):
            return True
    if dom and any(dom == hd or dom.endswith("." + hd) for hd in HELPDESK_SENDER_DOMAINS):
        if any(tok in combined for tok in ("received", "ticket", "request", "support staff", "support team", "do not reply")):
            return True
    return False


def is_out_of_office_reply(raw_reply: str, subject: str = "") -> bool:
    """Deterministic Out-of-Office detector so travel/vacation responders never turn into fake hot deals on LLM fallback."""
    fresh = _extract_fresh_reply_text(raw_reply)
    combined = f"{(subject or '').strip()}\n{fresh}".strip()
    return _matches_any(OUT_OF_OFFICE_PATTERNS, combined)


def _compute_reply_age_and_dt(reply_date: str):
    """Returns (age_hours, utc_sql_str) parsed safely from an RFC2822 email Date header."""
    if not reply_date:
        return 0.0, ""
    try:
        dt = email.utils.parsedate_to_datetime(reply_date.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        age_hours = max(0.0, (datetime.now(timezone.utc) - dt_utc).total_seconds() / 3600.0)
        return age_hours, dt_utc.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return 0.0, ""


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
        reply_from_email: str = "",
        reply_date: str = "",
        reply_subject: str = "",
        reply_from_name: str = "",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        conn = get_connection()
        cursor = conn.cursor()

        # Get lead and campaign info
        cursor.execute("""
        SELECT l.*, c.name as campaign_name, c.offer_description, c.icp_description, c.strategy_json,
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
        prior_lead_status = (lead.get("status") or "").strip().lower()
        target_reply_email = (reply_from_email or lead.get("email") or "").strip()
        fresh_reply = _extract_fresh_reply_text(reply_text) or (reply_text or "").strip()
        reply_age_hours, reply_utc_sql = _compute_reply_age_and_dt(reply_date)

        # Extract real human first/full name from display name or signature BEFORE generating reply
        extracted_dm_name = ""
        dm_now = (lead.get("decision_maker") or "").strip()
        if dm_now.lower() in ("", "owner", "team", "unknown", "manager"):
            cand_dn = re.sub(r"[^a-zA-Z\s.\-']", "", (reply_from_name or "").strip()).strip()
            if cand_dn and 1 <= len(cand_dn.split()) <= 3 and len(cand_dn) <= 35:
                if not any(bw in cand_dn.lower() for bw in ("admin", "info", "support", "service", "plumbing", "restoration", "llc", "inc", "team", "office", "quotes")):
                    extracted_dm_name = cand_dn
            if not extracted_dm_name:
                sig_m = re.search(
                    r"(?:thanks|regards|best|sincerely|cheers),?\s*\r?\n+\s*(?:\[image:[^\]]+\]\s*\r?\n+\s*)?([A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15})?)\s*(?:\r?\n|$)",
                    fresh_reply,
                    re.IGNORECASE,
                )
                if sig_m:
                    s_name = sig_m.group(1).strip()
                    if not any(bw in s_name.lower() for bw in ("team", "service", "restoration", "plumbing", "owner", "support", "office", "admin")):
                        extracted_dm_name = s_name
        if extracted_dm_name:
            lead["decision_maker"] = extracted_dm_name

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

        had_subsequent_followup = False
        if reply_utc_sql:
            overlap_row = cursor.execute(
                """
                SELECT COUNT(*) as cnt
                FROM outreach
                WHERE lead_id = ? AND status = 'sent'
                  AND sequence_step BETWEEN 2 AND 5
                  AND datetime(sent_at) > datetime(?)
                """,
                (lead_id, reply_utc_sql),
            ).fetchone()
            had_subsequent_followup = bool(overlap_row and overlap_row["cnt"] > 0)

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
        sent_breakup_touch5 = False
        prior_agent_replies = 0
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
            if h["sequence_step"] == 5 and h["status"] == "sent":
                sent_breakup_touch5 = True
            if h["status"] == "replied" and snippet:
                if h["sequence_step"] == 99 and sent_body:
                    prior_agent_replies += 1
                clean_snip = _extract_fresh_reply_text(snippet)
                if any(term in clean_snip.lower() for term in PRICE_QUERY_TERMS):
                    prior_price_asks += 1
                thread_lines.append(f"- Prospect previously wrote: {clean_snip[:350]}")
                if sent_body:
                    note = f" [Actions completed: {act_str}]" if act_str and act_str != "NONE" else ""
                    thread_lines.append(f"- You previously replied{note}: {sent_body[:350]}")
            elif h["sequence_step"] in (97, 98, 99) and h["status"] == "sent" and sent_body:
                label = "You personally followed up" if h["sequence_step"] == 99 else "Follow-up sent"
                thread_lines.append(f"- {label}: {sent_body[:320]}")
            elif h["sequence_step"] in (1, 2, 3, 4, 5) and sent_body:
                thread_lines.append(f"- Cold Touch {h['sequence_step']} sent: {sent_body[:280]}")

        current_asks_price = any(term in fresh_reply.lower() for term in PRICE_QUERY_TERMS)
        if not current_asks_price:
            pricing_stage = "NOT_ASKED"
        elif prior_price_asks == 0:
            pricing_stage = "FIRST_TIME_ASK"
        else:
            pricing_stage = "INSISTING_REPEAT_ASK"

        from core.campaign_profile import resolve_campaign_profile
        profile = resolve_campaign_profile(
            lead,
            campaign_id=lead.get("campaign_id"),
            icp=lead.get("icp_description") or "",
            offer=lead.get("offer_description") or "",
            name=lead.get("campaign_name") or "",
            strategy_json=lead.get("strategy_json"),
        )
        sender_name = profile["sender_name"]
        is_restoration = profile["is_restoration"]
        is_job = profile["is_job_search"]

        raw_offer = profile["offer"] or "24/7 Revenue Rescue: Missed-Call & Emergency Intake"
        safe_offer = re.sub(r"\s*\([^)]*\$\d+[^)]*\)", "", raw_offer).strip() if pricing_stage != "INSISTING_REPEAT_ASK" else raw_offer
        thread_context = "\n".join(thread_lines[-8:]) if thread_lines else "First inbound reply after cold outreach."

        raw_cal = (settings.CALCOM_LINK or "").strip()
        cal_link = raw_cal if (raw_cal and "your-agency" not in raw_cal.lower()) else ""
        stripe_link = (getattr(settings, "STRIPE_PAYMENT_LINK", "") or "") if is_restoration else ""
        stripe_note = f"\nCHECKOUT / ONBOARDING LINK (ONLY include when intent == ASYNC_DEAL_READY and they are ready to pay/activate now): {stripe_link}\n" if stripe_link else ""
        from core.feedback_loop import second_brain
        from core.ae_deal_room import ae_deal_room
        brain_heuristics = second_brain.get_second_brain_heuristics(
            for_replies=True,
            campaign_id=lead.get("campaign_id"),
            mode=profile["mode"],
        )
        objection_playbook = ae_deal_room.get_objection_playbook(fresh_reply, profile=profile) if (not is_job) else ""

        asks_free_or_trial = (is_restoration or profile.get("conversion_goal") == "free_trial") and any(
            tok in fresh_reply.lower()
            for tok in ("for free", "free trial", "free pilot", "free test", "is it free", "any trial", "try it free", "try free", "start trial", "sign up")
        )
        free_note = (
            "\nFREE / TRIAL CONVERSION GUIDANCE (ZERO-PRESSURE AUTONOMOUS TRIAL CLOSE):\n"
            "- If they ask if they can test/try it free or how the trial works: answer warmly YES — explain clearly how easy it is to try free right away without hopping on any call.\n"
            + (
                "- For local restoration: they can test it free on their own company phone for 7 days first ($97/mo only if they decide to keep it, zero annual contract). "
                "Share their preview/walkthrough or ask cleanly for the cell number to run an async sample test (NEVER push a meeting/call unless they explicitly ask for one).\n"
                if is_restoration
                else f"- Direct trial signup/onboarding link: {profile.get('trial_url') or profile.get('proof_url') or 'offer to send instant trial access on reply'}. Guide them smoothly to activate their free trial asynchronously over email (zero meeting requests unless they ask).\n"
            )
            if asks_free_or_trial
            else ""
        )

        if is_job:
            pricing_guidance = "CANDIDATE CAREER MODE: Never quote agency pricing, retainers, or dollar figures."
        elif not is_restoration:
            if pricing_stage == "FIRST_TIME_ASK":
                pricing_guidance = (
                    "PRICING STAGE = FIRST_TIME_ASK:\n"
                    "- Do NOT invent unverified price tiers; briefly explain scope depends on their setup and invite a quick chat or clarify what they need."
                )
            elif pricing_stage == "INSISTING_REPEAT_ASK":
                pricing_guidance = (
                    f"PRICING STAGE = INSISTING_REPEAT_ASK:\n- Stay grounded ONLY in exact offer terms: {raw_offer} (never invent numbers)."
                )
            else:
                pricing_guidance = "PRICING STAGE = NOT_ASKED:\n- Do NOT mention pricing unless intent is ASYNC_DEAL_READY."
        elif asks_free_or_trial:
            pricing_guidance = "PRICING STAGE = TRIAL_OFFER:" + free_note
        elif pricing_stage == "FIRST_TIME_ASK":
            offer_price_cfg = (getattr(settings, "OFFER_MONTHLY_PRICE", "") or "$39/mo").strip()
            pricing_guidance = (
                "PRICING STAGE = FIRST_TIME_ASK (FAST SELF-SERVE 2-EMAIL CLOSE):\n"
                "- Answer any operational/technical question clearly first in plain text.\n"
                f"- Share the simple flat price directly ({offer_price_cfg}, free 7-day trial on your own company phone first, zero lock-in, no sales call required) and include the live test link / checkout link if available."
            )
        elif pricing_stage == "INSISTING_REPEAT_ASK":
            offer_price_cfg = (getattr(settings, "OFFER_MONTHLY_PRICE", "") or "$39/mo").strip()
            pricing_guidance = (
                "PRICING STAGE = INSISTING_REPEAT_ASK (Prospect asked/insisted on price before and is pushing again):\n"
                f"- Share the straightforward offer clearly: try it completely free for 7 days on your company phone, and {offer_price_cfg} flat only if you keep it (zero setup lock-in or annual contract).\n"
                "- Keep it calm, warm, and zero-pressure without stuffing calendar links unless intent is MEETING_READY."
            )
        else:
            pricing_guidance = (
                "PRICING STAGE = NOT_ASKED:\n"
                "- Prospect did NOT ask about cost. NEVER mention money, fees, setup cost, or pricing at all unless intent is ASYNC_DEAL_READY or sharing their preview/trial activation path."
            )

        already_done_str = ", ".join(sorted(prior_actions_taken)) if prior_actions_taken else "None yet"

        timing_notes = []
        if reply_age_hours >= 36.0:
            days_late = max(1, int(round(reply_age_hours / 24.0)))
            timing_notes.append(
                f"IMPORTANT HUMAN HONESTY NOTE: This email arrived ~{days_late} day(s) ago. "
                "Open briefly with a casual human note (e.g., 'Thanks for your patience—just catching up on emails now.') without mentioning automation."
            )
        timing_block = ("\n" + "\n".join(timing_notes) + "\n") if timing_notes else ""

        from core.timezone_helper import suggest_two_exact_times_in_prospect_tz
        tz_slots = suggest_two_exact_times_in_prospect_tz(lead.get("location") or "")
        explicitly_demanded_link = bool(
            re.search(r"\b(?:calendly|cal\.com|calendar\s+link|scheduling\s+link|booking\s+link)\b", fresh_reply, re.IGNORECASE)
        )
        asks_contact_or_call = any(
            tok in fresh_reply.lower()
            for tok in ("contact detail", "contact info", "reach out", "schedule", "calendly", "calendar", "meet", "zoom", "google meet", "talk", "call", "chat", "time", "times", "today", "tomorrow")
        )
        sender_contact_block = (
            f"VERIFIED SENDER CONTACT INFO & SAME-DAY TIMEZONE SCHEDULING (SPEAK IN PROSPECT TIMEZONE {tz_slots['tz_abbr']}):\n"
            f"- Name: {sender_name}\n"
            f"- Direct Email: {inbox_email or 'this Gmail address'}\n"
            f"- Prospect Local Timezone & Current Clock: {tz_slots['local_time_str']} ({tz_slots['tz_name']})\n"
            f"- Exact Two Booking Slots To Offer (ALWAYS offer two exact times in {tz_slots['tz_abbr']}, NO booking links): {tz_slots['slots_phrase']}\n"
            + (
                f"- Booking Link (Use ONLY because prospect explicitly requested a link): {cal_link}\n"
                if (explicitly_demanded_link and cal_link)
                else "- Strictly NO calendar/Calendly links — offer those TWO EXACT TIMES in their timezone so they can reply with a time and book today.\n"
            )
            + "- Phone Number: None configured—when MEETING_READY, confirm their number and lock in one of the two exact times.\n"
        )

        offer_price = (getattr(settings, "OFFER_MONTHLY_PRICE", "") or "$39/mo").strip()
        demo_call_num = (getattr(settings, "DEMO_CALL_NUMBER", "") or "").strip()
        if is_restoration:
            demo_num_line = f"- Live try-it phone number (dial to test the missed-call flow instantly): {demo_call_num}\n" if demo_call_num else ""
            prompt = f"""
You are writing as {sender_name}, responding 1-on-1 to a local business owner or team member.
Think with real commercial sense and genuine human warmth: understand what they actually meant, respect boundaries immediately on declines, NEVER ramble about backend setup or claim to be a "developer"/"software builder", and make buying FAST and zero-friction (2-email close, no forced phone calls).

OUR SERVICE (Offer only when relevant—never push on declines!):
{safe_offer}

EXACT SERVICE FACTS (never invent stats or features):
- Done-for-you missed-call recovery & emergency job intake around your existing business number (zero number changes, nothing extra for field crews).
- When a call goes unanswered, the homeowner receives an immediate text for their address and a damage photo, sent directly to your dispatch team ready to book.
- Live deployment takes ~48 hours once confirmed (mention onboarding timing ONLY if they ask how fast/how setup works—do NOT dump backend setup details unasked).
- Simple self-serve offer (2-email close): show their LIVE interactive link FIRST (before any video), optional short walkthrough clip second, try free for 7 days on your own company phone, and {offer_price} flat only if you keep it (zero lock-in, no sales call required).
{demo_num_line}- STRICT NO-UNINVITED-CALL RULE: Handle questions, objections, demos, pricing, and trial activation 100% asynchronously like a helpful human over email. NEVER suggest a call, 10-minute call, or send any scheduling link unless the prospect explicitly asks to schedule/talk!

{pricing_guidance}
{timing_block}
{sender_contact_block}

{f"RESPECTFUL CONTEXT GUIDANCE:\n{objection_playbook}\n\n" if objection_playbook else ""}{f"LEARNINGS FROM PAST REPLIES:\n{brain_heuristics}\n" if brain_heuristics else ""}THREAD HISTORY (PRIOR MESSAGES FOR THIS LEAD):
{thread_context}
RESOURCES ALREADY SENT PREVIOUSLY TO THIS LEAD (Do NOT repeat these): {already_done_str}

PROSPECT:
- Company: {lead.get('company_name')}
- Replying From: {target_reply_email}
- Website: {lead.get('website')}
- Location: {lead.get('location', 'USA')}

INCOMING PROSPECT MESSAGE (READ CAREFULLY—RESPOND TO WHAT THEY ACTUALLY SAID):
"{fresh_reply}"
{stripe_note}

AUTONOMOUS RESOURCES & SMALL TASKS YOU CAN EXECUTE BEFORE REPLYING:
Choose up to 2 from this exact list ONLY when genuinely helpful and welcome (NEVER on declines, wrong company, simple polite answers, OOO, or UNSUBSCRIBE):
- "ATTACH_DEMO_VIDEO": Attaches our short walkthrough video file + shares our Loom link (made for a local restoration business showing the missed-call workflow) ONLY when the prospect asks to see a demo, video, Loom, walkthrough, or example of how it works.
- "BUILD_CUSTOM_INTAKE_MOCKUP": Generates an interactive mobile preview tailored specifically for their company ONLY when they explicitly asked for a visual mockup/example page.
- "RUN_SITE_INTAKE_AUDIT": Inspects their site ONLY when they asked you to check their website/form.
- "CREATE_ONEPAGER_WORKFLOW_BRIEF": Generates a 1-page written overview ONLY when they explicitly asked for written info/details to review or share.
- "NONE": Pure human conversation (Best 90% of the time!).

HOW A REALLY GOOD HUMAN HANDLES EVERY TYPE OF REPLY:
1. "UNSUBSCRIBE": They asked to stop, remove them, said "no thanks" / "not interested", sounded irritated, called it spam/automated AI, or already told us no before -> chosen_actions=["NONE"], recommended_response="". Never argue or send a last word.
2. "WRONG_PERSON": They said wrong company, wrong number, "didn't do a job on Riverside St", or we don't do that work -> chosen_actions=["NONE"]. If polite, leave recommended_response="So sorry about the mix-up on our end - appreciate you letting me know, and I won't bother you again.\n\n- {sender_name}" (or "" if annoyed).
3. "POLITE_DECLINE": They clearly let us know they already have live coverage, said the file is closed, said "we'll keep that in mind if anything comes up", acknowledged receiving our final/closing note without asking a question, or declined politely -> chosen_actions=["NONE"]. Respect them completely! NEVER challenge their process, NEVER ask a sales question, and NEVER push for a call. Leave recommended_response="" when replying after Touch 5 or after a prior closing reply, or at most 1 brief kind line ("Appreciate the update - wishing your team a great week ahead.\n\n- {sender_name}").
4. "ACKNOWLEDGEMENT": They actually engaged by explaining how their crew handles calls/photos today WITHOUT closing the door or saying "noted/keep in mind" -> Reply warmly like a real person (greet them by first name if known), appreciate what they shared without parroting it, give one practical point on after-hours voicemails, and gently ask if they'd like to see the quick 1-minute walkthrough we made for a local restoration shop (ZERO call push, ZERO Calendly links, ZERO localhost URLs!).
5. "QUESTION" / "OBJECTION": Genuine curiosity, pricing, free trial, or "show me / how does it work / send a demo" reply -> If they asked for a demo/video/walkthrough, include "ATTACH_DEMO_VIDEO" and explain naturally we put that walkthrough together for a local restoration business to show the workflow (zero call pressure!). Otherwise answer directly like {sender_name} (do NOT volunteer unasked pricing numbers on FIRST_TIME_ASK), share NO Calendly URL unless intent == MEETING_READY, and close naturally.
6. "MEETING_READY": Asked for contact details, asked to talk/meet, said "send times", or confirmed interest in talking -> Reply warmly and decisively right away as {sender_name} to BOOK THE SAME DAY when possible. Always talk in their timezone ({tz_slots['tz_abbr']}) and give TWO EXACT TIMES ({tz_slots['slots_phrase']}) instead of dropping any calendar link (only include {cal_link} if they explicitly asked for a link). Never promise unscheduled cold calls and never invent a phone number!
7. "ASYNC_DEAL_READY": Explicitly ready to activate/buy now -> Clear, thorough setup details + baseline pricing/checkout link.
8. "OUT_OF_OFFICE": Auto-responder -> chosen_actions=["NONE"], recommended_response="".

STRICT VOICE RULES:
- Address them by first name ("Hi Maria,") when known; ALWAYS sound like a real founder ({sender_name}) typing a natural message, NEVER an AI assistant.
- BANNED AI CLICHES & AI FORMATTING: Never use unicode em-dashes (—) or en-dashes; use regular hyphens (-) or commas. Never write "I hear you", "solid approach", "solid process", "effective approach", "tiny friction point", "smooth out", "capture flow", "intake log", "current workflow", "helps me understand", "before they dial the next", "15-second SMS", "I'd love to", "delighted", "streamline", "anything else you'd like to discuss", "Growth Partner", placeholders like "[Name]", "$X", or semicolons.
- Never repeat features already stated in THREAD HISTORY.
- Sign-off rule: ALWAYS sign replies naturally as {sender_name} ("Thanks,\n{sender_name}" or "- {sender_name}") so the prospect clearly knows a real human wrote it (NEVER "Warm regards", "Best regards", "Sincerely", or "Growth Partner").

Return a JSON object with keys:
"intent", "is_hot_lead", "chosen_actions", "recommended_response", "reasoning"
"""
            system_prompt = (
                f"You are writing as {sender_name}, running a done-for-you B2B missed-call recovery service for local restoration contractors. "
                "Be respectful, concise, commercially clear, and ready to get things done—never claim to be a developer/software builder, never lecture on technical wiring unasked, and never sound automated or pushy."
            )
        else:
            trial_url_cfg = (profile.get("trial_url") or profile.get("proof_url") or "").strip()
            conv_goal = profile.get("conversion_goal") or "async_or_meeting_if_asked"
            trial_playbook = str((profile.get("strategy") or {}).get("trial_close_playbook") or "").strip()
            proof_block = f"- Verified Proof / Demo Link (share ONLY if helpful/asked): {profile['proof_url']}\n" if profile.get("proof_url") else ""
            trial_block = f"- Free Trial / Onboarding Link: {trial_url_cfg}\n" if trial_url_cfg else ""
            goal_guidance = (
                f"CONVERSION OBJECTIVE = {conv_goal}:\n"
                + (
                    "- Converse naturally like a thoughtful human founder across multi-turn replies to answer questions, resolve doubts/objections calmly, and guide the prospect to start the FREE TRIAL directly over email.\n"
                    "- NEVER suggest a call, demo call, or Calendly link unless the prospect explicitly asks for a call or meeting!\n"
                    + (f"- Trial closing guidance: {trial_playbook}\n" if trial_playbook else "")
                    if not is_job
                    else ""
                )
            )
            persona_desc = (
                f"{sender_name}, a software engineering / AI builder reaching out personally about internships or engineering roles"
                if is_job
                else f"{sender_name}, a helpful founder conversing 1-on-1 about: {safe_offer} (for {profile['icp']})"
            )
            prompt = f"""
You are writing 1-on-1 as {persona_desc}.
NEVER mention water damage restoration, missed-call SMS, homeowners, or damage photos unless the prospect asked or it is explicitly in OUR OFFER below.

OUR OFFER / BACKGROUND:
{safe_offer}
{proof_block}{trial_block}{goal_guidance}{pricing_guidance}
{timing_block}
{sender_contact_block}
{f"RESPECTFUL CONTEXT GUIDANCE:\n{objection_playbook}\n\n" if objection_playbook else ""}{f"LEARNINGS FROM PAST REPLIES:\n{brain_heuristics}\n" if brain_heuristics else ""}THREAD HISTORY:
{thread_context}

PROSPECT:
- Company: {lead.get('company_name')}
- Replying From: {target_reply_email}
- Website: {lead.get('website')}
- Location: {lead.get('location', 'USA')}

INCOMING MESSAGE:
"{fresh_reply}"

INSTRUCTIONS:
- chosen_actions MUST ALWAYS be ["NONE"].
- Classify intent strictly as one of: "UNSUBSCRIBE", "WRONG_PERSON", "POLITE_DECLINE", "ACKNOWLEDGEMENT", "QUESTION", "OBJECTION", "ASYNC_DEAL_READY", "MEETING_READY", "OUT_OF_OFFICE", "NEEDS_HUMAN_REVIEW".
- Use "ASYNC_DEAL_READY" when they agree to start the free trial / ask for trial signup / want to buy/pay now.
- On declines / "not hiring right now" / wrong person: respect boundaries politely in 1 sentence or leave empty.
- On questions / objections / skepticism: answer honestly like a human in 2-5 warm sentences, remove risk/friction without pushing calls, and close with ONE easy next step toward the free trial / goal.
- On MEETING_READY (ONLY if they explicitly asked to talk/meet/interview): share `{inbox_email}`, talk in their timezone ({tz_slots['tz_abbr']}), and propose TWO EXACT TIMES ({tz_slots['slots_phrase']}) with NO booking links (only share link if explicitly requested).
- Sign cleanly with `- {sender_name}` or `Thanks,\n{sender_name}` using plain ASCII hyphens only (no em-dashes, no placeholders like [Name]).

Return ONLY JSON: "intent", "is_hot_lead", "chosen_actions", "recommended_response", "reasoning"
"""
            system_prompt = f"You are writing 1-on-1 as {sender_name} with genuine human warmth, zero fake claims, no uninvited meeting pushes, and clear conversion focus."

        # Deterministic Pre-LLM Opt-Out / Wrong-Recipient / Polite-Decline / Post-Closing Guards
        fresh_low = fresh_reply.lower()
        has_question_or_demo_interest = (
            "?" in fresh_reply
            or bool(re.search(r"\b(?:demo|video|loom|show\s+(?:us|me)|walkthrough|pricing|how\s+(?:does|much)|schedule|calendly|call\s+me)\b", fresh_low))
        )
        is_post_close_courtesy = (
            (sent_breakup_touch5 or prior_agent_replies >= 1)
            and not has_question_or_demo_interest
            and (
                _matches_any(POLITE_DECLINE_PATTERNS, fresh_reply)
                or _matches_any(POST_CLOSE_PASSIVE_PATTERNS, fresh_reply)
            )
        )
        if is_explicit_opt_out(reply_text):
            analysis = {
                "intent": "UNSUBSCRIBE",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": "",
                "reasoning": "Deterministic opt-out or boundary phrase detected in prospect reply.",
            }
        elif is_helpdesk_auto_ack(reply_text, from_email=reply_from_email, subject=reply_subject):
            analysis = {
                "intent": "OUT_OF_OFFICE",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": "",
                "reasoning": "Automated helpdesk / ticketing receipt detected (not a human prospect reply).",
            }
        elif is_out_of_office_reply(reply_text, subject=reply_subject):
            analysis = {
                "intent": "OUT_OF_OFFICE",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": "",
                "reasoning": "Deterministic Out-of-Office / business-travel auto-responder detected.",
            }
        elif is_wrong_recipient_reply(reply_text):
            analysis = {
                "intent": "WRONG_PERSON",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": (
                    f"So sorry about the mix-up on our end - appreciate you letting me know, and I won't bother you again.\n\n- {sender_name}"
                ) if (prior_lead_status not in ("unsubscribed", "not_interested") and prior_agent_replies == 0) else "",
                "reasoning": "Prospect noted wrong company/recipient; closing graciously with zero pitch.",
            }
        elif is_polite_decline_reply(reply_text) or is_post_close_courtesy:
            stay_silent = (prior_lead_status in ("unsubscribed", "not_interested")) or sent_breakup_touch5 or (prior_agent_replies >= 1)
            analysis = {
                "intent": "POLITE_DECLINE",
                "is_hot_lead": False,
                "chosen_actions": ["NONE"],
                "recommended_response": "" if stay_silent else (
                    f"Appreciate you letting me know - wishing your team a great week ahead.\n\n- {sender_name}"
                ),
                "reasoning": "Prospect closed the thread or declined politely; respecting boundary without pushing.",
            }
        else:
            try:
                with llm_priority("high"):
                    analysis = await llm.generate_json(prompt, system_prompt)
            except Exception as _llm_err:
                print(f"[ReplyAgent] LLM analysis fallback notice: {_llm_err}")
                analysis = {"raw_response": str(_llm_err)}

        # If LLM failed or returned unparsed/mock output, NEVER auto-send canned fallback copy!
        llm_failed = (
            not isinstance(analysis, dict)
            or "raw_response" in analysis
            or not analysis.get("intent")
        )
        if llm_failed:
            fresh_low = fresh_reply.lower()
            no_go_toks = ("no thanks", "not interested", "stop", "unsubscribe", "remove me", "wrong email", "wrong person")
            has_no_go = any(tok in fresh_low for tok in no_go_toks) or fresh_low.strip(".!, \r\n") in ("no", "nope", "nah", "pass", "not now")
            is_money_fb = is_money_or_purchase_inquiry(fresh_reply, pricing_stage=pricing_stage)
            explicit_booking = bool(
                re.search(
                    r"\b(?:booked|scheduled\s+(?:on\s+)?calendly|calendar\s+invite|confirmed\s+(?:for|on)|see\s+you\s+(?:on|at)|locked\s+in)\b"
                    r"|(?:monday|tuesday|wednesday|thursday|friday|tomorrow)\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?",
                    fresh_reply,
                    re.IGNORECASE,
                )
            )
            explicit_demo_ask = bool(
                (not has_no_go)
                and (not is_money_fb)
                and (
                    re.search(r"\b(?:preview|demo|video|walkthrough|loom|clip|sample|mockup|show\s+(?:me|us)|how\s+(?:it|this)\s+works)\b", fresh_low)
                    or re.search(r"\b(?:send|share)\s+(?:me\s+|us\s+)?(?:the\s+)?(?:preview|demo|video|walkthrough|link)\b", fresh_low)
                )
            ) and not bool(re.search(r"\b(?:calendar\s+link|calendly|book\s+a\s+call|schedule\s+a\s+call)\b", fresh_low))
            explicit_sched_ask = bool(
                re.search(
                    r"\b(?:calendar\s+link|calendly|contact\s+(?:detail|info)|send\s+(?:me\s+)?(?:the\s+)?link|when\s+can\s+we\s+(?:talk|chat|call)|what\s+times?\s+work|hop\s+on\s+a\s+call|schedule\s+a\s+call|let'?s\s+(?:talk|chat|meet|connect))\b",
                    fresh_reply,
                    re.IGNORECASE,
                )
            ) and (not has_no_go) and (not is_money_fb) and not any(tok in fresh_low for tok in ("video", "recorded"))
            if is_money_fb:
                intent = "NEEDS_HUMAN_REVIEW"
                is_hot = True
                analysis = {
                    "intent": "NEEDS_HUMAN_REVIEW",
                    "is_hot_lead": True,
                    "chosen_actions": ["NONE"],
                    "recommended_response": "",
                    "reasoning": "Money/purchase inquiry detected while LLM was unavailable; escalating directly to human owner.",
                }
            elif explicit_booking:
                intent = "MEETING_READY"
                is_hot = True
                analysis = {
                    "intent": "MEETING_READY",
                    "is_hot_lead": True,
                    "chosen_actions": ["NONE"],
                    "recommended_response": "Got that locked in on the calendar—look forward to connecting soon.\n\n- Ansh",
                    "reasoning": "Explicit Calendly/time confirmation preserved cleanly while LLM was unavailable.",
                }
            elif (not is_restoration) and (not is_job) and profile.get("conversion_goal") == "free_trial" and asks_free_or_trial and (not has_no_go):
                intent = "ASYNC_DEAL_READY"
                is_hot = True
                analysis = {
                    "intent": "ASYNC_DEAL_READY",
                    "is_hot_lead": True,
                    "chosen_actions": ["NONE"],
                    "recommended_response": "",
                    "reasoning": "Prospect expressed interest in starting the free trial while LLM was unavailable; triggering deterministic trial onboarding reply.",
                }
            elif explicit_demo_ask:
                intent = "QUESTION"
                is_hot = True
                demo_actions = ["ATTACH_DEMO_VIDEO", "BUILD_CUSTOM_INTAKE_MOCKUP"] if is_restoration else ["ATTACH_DEMO_VIDEO"]
                analysis = {
                    "intent": "QUESTION",
                    "is_hot_lead": True,
                    "chosen_actions": demo_actions,
                    "recommended_response": "",
                    "reasoning": "Explicit preview/demo request handled deterministically with video & preview delivery while LLM was unavailable.",
                }
            elif explicit_sched_ask:
                intent = "MEETING_READY"
                is_hot = True
                slot_line = f"Does {tz_slots['slots_phrase']} work for a quick 10-minute chat?"
                link_tail = f"\n\nHere is my direct calendar link as well if you prefer picking a slot directly: {cal_link}" if (explicitly_demanded_link and cal_link.startswith("http") and "your-agency" not in cal_link.lower()) else ""
                analysis = {
                    "intent": "MEETING_READY",
                    "is_hot_lead": True,
                    "chosen_actions": ["NONE"],
                    "recommended_response": (
                        f"Happy to connect cleanly while this is fresh. {slot_line}{link_tail}\n\n"
                        f"My direct email is {inbox_email or 'this address'} — reply with whichever time works best and I'll lock it in right away.\n\nThanks,\n{sender_name}"
                    ),
                    "reasoning": f"Explicit scheduling/contact request handled immediately with two exact {tz_slots['tz_abbr']} times (same-day priority, no link) while LLM was unavailable.",
                }
            else:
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
            if intent not in {
                "ASYNC_DEAL_READY", "MEETING_READY", "QUESTION", "OBJECTION",
                "ACKNOWLEDGEMENT", "POLITE_DECLINE", "WRONG_PERSON",
                "OUT_OF_OFFICE", "UNSUBSCRIBE", "NEEDS_HUMAN_REVIEW",
            }:
                intent = "QUESTION"
            # Only downgrade ACKNOWLEDGEMENT when explicit passive/decline close cues appear (never drop 'Sounds good, let's do it')
            if (prior_lead_status == "not_interested" or sent_breakup_touch5 or prior_agent_replies >= 1) and intent in ("POLITE_DECLINE", "WRONG_PERSON", "ACKNOWLEDGEMENT") and not has_question_or_demo_interest:
                if intent != "ACKNOWLEDGEMENT" or _matches_any(POST_CLOSE_PASSIVE_PATTERNS, fresh_reply) or _matches_any(POLITE_DECLINE_PATTERNS, fresh_reply):
                    intent = "POLITE_DECLINE"
                    analysis["recommended_response"] = ""
            is_hot = bool(analysis.get("is_hot_lead", False)) or intent in ("MEETING_READY", "ASYNC_DEAL_READY", "NEEDS_HUMAN_REVIEW")

        raw_actions = analysis.get("chosen_actions") or []
        if isinstance(raw_actions, str):
            raw_actions = [raw_actions]

        # When prospect asks for preview/demo/video OR says yes to seeing the live preview link,
        # attach BOTH their custom branded intake preview AND walkthrough video (without localhost or uninvited Calendly pressure!)
        offered_preview_in_thread = any(tok in thread_context.lower() for tok in ("preview", "live link", "intake page", "clip", "try it"))
        fresh_low_demo = fresh_reply.lower()
        is_money_or_purchase = is_money_or_purchase_inquiry(fresh_reply, intent=intent, pricing_stage=pricing_stage)
        asks_scheduling_link = bool(
            re.search(r"\b(?:calendar\s+link|calendly|book\s+(?:a\s+)?(?:call|time|meeting)|schedule\s+(?:a\s+)?(?:call|time|meeting))\b", fresh_low_demo)
        )
        wants_preview_or_demo = bool(
            (not is_money_or_purchase)
            and (not asks_scheduling_link)
            and (intent != "NEEDS_HUMAN_REVIEW")
            and re.search(
                r"\b(?:video|recording|record\s+(?:a|one)|loom|clip|send\s+(?:me\s+|over\s+)?(?:a\s+|the\s+)?(?:demo|preview|walkthrough)|watch\s+(?:a\s+)?demo|show\s+(?:us|me)|walkthrough|walk\s+through|sample|see\s+(?:it|how\s+it\s+works)|preview|live\s+link|try\s+it|test\s+(?:it|page))\b"
                + (r"|^\s*(?:yes|yeah|yep|sure|ok|okay|please|go\s+ahead|sounds\s+good)\b" if (offered_preview_in_thread and pricing_stage != "FIRST_TIME_ASK") else ""),
                fresh_low_demo,
            )
        )
        has_demo_asset = bool(
            (str(getattr(settings, "DEMO_VIDEO_URL", "") or "").strip().startswith("http"))
            or (BASE_DIR / "demo_video" / "25s_revenue_rescue_demo.webm").exists()
        )
        if not is_restoration:
            valid_actions = []
        elif wants_preview_or_demo and intent in ("QUESTION", "OBJECTION", "MEETING_READY", "ASYNC_DEAL_READY", "ACKNOWLEDGEMENT", "NEEDS_HUMAN_REVIEW"):
            desired_actions: List[str] = []
            # Link FIRST, video SECOND (per US buyer feedback: immediate interactive proof beats video)
            if "BUILD_CUSTOM_INTAKE_MOCKUP" not in prior_actions_taken:
                desired_actions.append("BUILD_CUSTOM_INTAKE_MOCKUP")
            if has_demo_asset and "ATTACH_DEMO_VIDEO" not in prior_actions_taken:
                desired_actions.append("ATTACH_DEMO_VIDEO")
            if desired_actions:
                if intent == "NEEDS_HUMAN_REVIEW":
                    intent = "QUESTION"
                is_hot = True
                valid_actions = desired_actions[:2]
                analysis["reasoning"] = "Prospect asked for preview/demo; sending live interactive preview link FIRST + test number (if set) + short video + transparent self-serve pricing."
            elif intent in ("MEETING_READY", "ASYNC_DEAL_READY", "QUESTION", "ACKNOWLEDGEMENT", "OBJECTION"):
                valid_actions = []
            else:
                intent = "NEEDS_HUMAN_REVIEW"
                is_hot = True
                valid_actions = []
                analysis["reasoning"] = "Prospect reply requires manual review."
        elif intent in ("UNSUBSCRIBE", "OUT_OF_OFFICE", "POLITE_DECLINE", "WRONG_PERSON", "NEEDS_HUMAN_REVIEW"):
            valid_actions = []
        elif intent == "ACKNOWLEDGEMENT" and not has_question_or_demo_interest:
            valid_actions = []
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

        response_draft = str(analysis.get("recommended_response") or "").strip()

        # Grounded second-pass rewrite ONLY when small tasks ran (so email accurately cites live findings & exact attachments)
        if executed_actions or action_notes:
            notes_block = "\n".join(f"- {n}" for n in action_notes)
            compose_prompt = f"""
You just prepared a helpful resource for this person before replying. Write the final plain-text email response to send in the exact Gmail thread.

PROSPECT: {lead.get('company_name')} ({lead.get('location', 'USA')})
INTENT: {intent}
INCOMING REPLY: "{fresh_reply}"
THREAD HISTORY:
{thread_context}
{timing_block}
VERIFIED COMPLETED RESOURCES (Quote ONLY facts/links/attachments below—NEVER invent anything else):
{notes_block}

{pricing_guidance}
{sender_contact_block}

RULES:
- Write like a real person ({sender_name}) replying 1-on-1 - warm, direct, grounded, NEVER introduce yourself as a "developer" or "software builder" unless this is a career campaign, never dump technical setup mechanics unasked.
- Normalize punctuation naturally (regular hyphens '-', commas, periods - zero unicode em-dashes).
- NEVER invent stats, client names, or phone numbers.
- If BUILD_CUSTOM_INTAKE_MOCKUP / ATTACH_DEMO_VIDEO ran on a restoration campaign, put the LIVE INTERACTIVE LINK (or attached HTML preview) FIRST before mentioning the short video walkthrough (so they tap and test it immediately), include any live test phone number from notes above, state the clear flat monthly rate ({offer_price}, free 7-day trial, zero contract, no call required{f", checkout link: {stripe_link}" if stripe_link else ""}), and avoid pushy call pressure or localhost URLs.
- Enforce PRICING STAGE strictly (write ZERO uninvited dollar figures on bare FIRST_TIME_ASK / NOT_ASKED unless executing a trial/preview delivery, asks_free_or_trial, or ASYNC_DEAL_READY).
- ALWAYS sign casually as {sender_name} ("Thanks,\n{sender_name}" or "- {sender_name}"; never "Warm regards" / "Growth Partner").

Return JSON: {{"recommended_response": string}}
"""
            try:
                composed = await llm.generate_json(compose_prompt, system_prompt)
                if isinstance(composed, dict) and composed.get("recommended_response"):
                    response_draft = str(composed["recommended_response"]).strip()
            except Exception as e:
                print(f"[ReplyAgent] Grounded compose notice: {e}")

        # Zero canned fallback copy: enforce non-price rule by clean rewrite or safe NEEDS_HUMAN_REVIEW hold,
        # while NEVER dropping an explicit requested demo/preview delivery when LLM is down/rate-limited.
        allow_trial_quote = (
            asks_free_or_trial
            or intent == "ASYNC_DEAL_READY"
            or "BUILD_CUSTOM_INTAKE_MOCKUP" in executed_actions
            or "ATTACH_DEMO_VIDEO" in executed_actions
        )
        if not response_draft and is_restoration and ("ATTACH_DEMO_VIDEO" in executed_actions or "BUILD_CUSTOM_INTAKE_MOCKUP" in executed_actions):
            ext_demo = str(getattr(settings, "DEMO_VIDEO_URL", "") or "").strip()
            portal_base = (getattr(settings, "PORTAL_PREVIEW_BASE_URL", "") or "").strip().rstrip("/")
            offer_price = (getattr(settings, "OFFER_MONTHLY_PRICE", "") or "$39/mo").strip()
            demo_call_num = (getattr(settings, "DEMO_CALL_NUMBER", "") or "").strip()
            dm_first = ""
            raw_dm_f = (lead.get("decision_maker") or "").strip()
            if raw_dm_f and raw_dm_f.lower() not in ("owner", "team", "dispatch", "manager", "unknown"):
                dm_first = raw_dm_f.split()[0].strip(",.")
            greet_line = f"Hi {dm_first}," if dm_first else "Hi there,"
            parts_fb = [greet_line]
            if portal_base.startswith("http") and "localhost" not in portal_base.lower():
                co_q = lead.get("company_name") or "your team"
                from urllib.parse import urlencode as _ue
                live_link = f"{portal_base}/?{_ue({'company': co_q, 'city': lead.get('location') or 'Local'})}"
                parts_fb.append(f"Here is the live interactive page built for {co_q} so you can test it on your phone right now:\n{live_link}")
            else:
                parts_fb.append(f"Attached the live interactive sample preview tailored for {lead.get('company_name') or 'your team'} — open it on any phone or browser to try it.")
            if demo_call_num:
                parts_fb.append(f"You can also dial {demo_call_num} to test the missed-call flow live.")
            if ext_demo.startswith("http"):
                parts_fb.append(f"Short walkthrough video (if you want a quick look): {ext_demo}")
            pay_tail = f"\nActivate anytime here: {stripe_link}" if stripe_link else ""
            parts_fb.append(
                f"Simple self-serve setup: try it free on your own company phone for 7 days, then {offer_price} flat only if you keep it (zero contract, no phone call needed).{pay_tail}"
            )
            parts_fb.append(f"Thanks,\n{sender_name}")
            response_draft = "\n\n".join(parts_fb)
        elif not response_draft and (not is_restoration) and (not is_job) and profile.get("conversion_goal") == "free_trial" and asks_free_or_trial:
            trial_target = (profile.get("trial_url") or profile.get("proof_url") or "").strip()
            dm_first = ""
            raw_dm_f = (lead.get("decision_maker") or "").strip()
            if raw_dm_f and raw_dm_f.lower() not in ("owner", "team", "founder", "manager", "unknown"):
                dm_first = raw_dm_f.split()[0].strip(",.")
            greet_line = f"Hi {dm_first}," if dm_first else "Hi there,"
            if trial_target.startswith("http"):
                response_draft = (
                    f"{greet_line}\n\n"
                    f"Yes, you can start your free trial right here with zero card or call needed: {trial_target}\n\n"
                    f"Feel free to reply right here if you hit any question setting it up for {lead.get('company_name') or 'your team'}.\n\n"
                    f"Thanks,\n{sender_name}"
                )
                intent = "ASYNC_DEAL_READY"
            else:
                response_draft = (
                    f"{greet_line}\n\n"
                    f"Happy to get your free trial activated for {lead.get('company_name') or 'your team'} right away—no call required.\n\n"
                    f"Just reply with the best email for the workspace and I'll turn on trial access right now.\n\n"
                    f"Thanks,\n{sender_name}"
                )
                intent = "ASYNC_DEAL_READY"

        if intent in ("OUT_OF_OFFICE", "UNSUBSCRIBE", "NEEDS_HUMAN_REVIEW"):
            response_draft = ""
        elif (
            response_draft
            and pricing_stage in ("FIRST_TIME_ASK", "NOT_ASKED")
            and intent in ("QUESTION", "OBJECTION", "ACKNOWLEDGEMENT")
            and not allow_trial_quote
            and "$" in response_draft
        ):
            try:
                re_res = await llm.generate_json(
                    f'Rewrite this reply warmly with ZERO dollar signs ($), dollar figures, or placeholders like $X/$Y:\n"{response_draft}"\nReturn JSON: {{"recommended_response": string}}',
                    "Remove all dollar figures and symbols cleanly while keeping the reply warm and natural.",
                )
                rewritten = str((re_res or {}).get("recommended_response") or "").strip()
                if rewritten and "$" not in rewritten:
                    response_draft = rewritten
                else:
                    intent = "NEEDS_HUMAN_REVIEW"
                    is_hot = True
                    response_draft = ""
                    attachments = []
            except Exception:
                intent = "NEEDS_HUMAN_REVIEW"
                is_hot = True
                response_draft = ""
                attachments = []

        # Strict zero-pitch / zero-interrogation enforcement for graceful closes
        if intent in ("POLITE_DECLINE", "WRONG_PERSON") and response_draft:
            draft_low = response_draft.lower()
            has_pushy_pitch = (
                "?" in response_draft
                or "calendly" in draft_low
                or "$" in response_draft
                or any(tok in draft_low for tok in ("15-min", "15 min", "quick call", "demo", "video", "48 hour", "48-hour", "friction"))
            )
            if has_pushy_pitch or len(response_draft.split()) > 35:
                if intent == "WRONG_PERSON":
                    response_draft = "So sorry about the mix-up on our end—appreciate you letting me know, and I won't bother you again."
                elif is_restoration:
                    response_draft = "Appreciate you letting me know—respect how cleanly your team handles calls. Wishing you a great week ahead."
                elif is_job:
                    response_draft = "Appreciate you letting me know—thank you for your time and wishing the team a great week ahead."
                else:
                    response_draft = "Appreciate the clear update—thanks for getting back to me and wishing your team a great week ahead."

        def _polish_draft(raw_text: str) -> str:
            txt = str(raw_text or "").strip()
            if not txt:
                return ""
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
                txt = re.sub(pat, greeting_name, txt, flags=re.IGNORECASE)
            txt = re.sub(
                r"\[Company(?: Name)?\]|\{company(?:_name)?\}",
                lead.get("company_name") or "your team",
                txt,
                flags=re.IGNORECASE,
            )
            txt = re.sub(
                r"\[Your Name\]|\{sender_name\}",
                sender_name,
                txt,
                flags=re.IGNORECASE,
            )
            txt = re.sub(
                r"(?im)\n*(?:warm\s+regards|best\s+regards|kind\s+regards|sincerely|respectfully)[\s,]*(?:\r?\n)*(?:-?\s*(?:ansh|growth partner))?\s*$",
                "",
                txt,
            ).strip()
            txt = txt.replace("\u2014", " - ").replace("\u2013", "-").replace("\u2011", "-")
            txt = re.sub(r" {2,}", " ", txt)
            txt = re.sub(
                r"\s*(?:or\s+)?(?:you can\s+)?(?:call|reach|text)\s+(?:me\s+)?(?:on\s+(?:my\s+phone\s+)?at|at)\s+(?:\+?1[-.\s]?)?\(?555\)?[-.\s]?\d{3}[-.\s]?\d{4}",
                "",
                txt,
                flags=re.IGNORECASE,
            )
            txt = re.sub(
                r"\s*or\s+on\s+my\s+phone\s+at\s+(?:\+?1[-.\s]?)?\(?555\)?[-.\s]?\d{3}[-.\s]?\d{4}",
                "",
                txt,
                flags=re.IGNORECASE,
            )
            if cal_link.startswith("http") and "your-agency" not in cal_link.lower():
                txt = re.sub(
                    r"https?://(?:calendly|cal)\.com/[A-Za-z0-9_/-]*",
                    lambda m: m.group(0) if m.group(0).rstrip(".") == cal_link else cal_link,
                    txt,
                    flags=re.IGNORECASE,
                )
            txt = re.sub(r"(?im)\n*(?:-\s*)?growth\s+partner\s*$", "", txt).strip()
            if txt and sender_name.lower() not in txt.splitlines()[-1].lower() and (len(txt.splitlines()) < 2 or sender_name.lower() not in txt.splitlines()[-2].lower()):
                txt = f"{txt}\n\nThanks,\n{sender_name}"
            return txt

        # Pre-send Human Kindness & Quality Critic Gate (polish both before and after!)
        if response_draft and intent not in ("OUT_OF_OFFICE", "UNSUBSCRIBE", "NEEDS_HUMAN_REVIEW"):
            response_draft = _polish_draft(response_draft)
            if response_draft and intent not in ("POLITE_DECLINE", "WRONG_PERSON"):
                try:
                    critic_prompt = (
                        f"PROSPECT'S MESSAGE:\n\"{fresh_reply[:600]}\"\n\n"
                        f"DETECTED INTENT: {intent}\n"
                        f"PRICING STAGE: {pricing_stage}\n"
                        f"DELAY / FOLLOW-UP OVERLAP: age_hours={round(reply_age_hours, 1)}, overlap_followup={had_subsequent_followup}\n\n"
                        f"OUR PROPOSED REPLY:\n\"{response_draft[:800]}\"\n\n"
                        "Judge this strictly as a kind, grounded human being.\n"
                        "Set send_ok=false if ANY of these apply:\n"
                        "1. The prospect seems annoyed, uninterested, declining, calling us automated AI, or asking us to stop.\n"
                        "2. Our reply ignores what they actually said, parrots their sentence back robotically, sounds pushy/interrogating, or uses AI clichés ('I hear you—', 'tiny friction point', 'solid approach', 'solid process', 'effective approach', 'streamline', 'current workflow', 'helps me understand').\n"
                        "3. Our reply invents a fake phone number, fake percentage stat, placeholders like [Name], or continues claiming a specific job like 'Riverside St.'.\n"
                        "4. PRICING STAGE is FIRST_TIME_ASK or NOT_ASKED and our reply writes ANY '$' symbol or price estimate ($X to $Y, $497, $99). Note: on FIRST_TIME_ASK, NOT quoting numbers and offering to discuss exact pricing based on their setup IS intentional and GOOD—do NOT ask to add numbers.\n"
                        f"5. If overlap_followup is true or age_hours >= 24, our reply pretends it's an instant reply without briefly acknowledging the delay.\n"
                        + f"6. Note: When DETECTED INTENT is MEETING_READY, propose TWO EXACT TIMES in their timezone ({tz_slots['tz_abbr']}: {tz_slots['slots_phrase']}) with NO scheduling links (unless they explicitly asked for a link).\n"
                        + ("7. Check if our draft unnecessarily calls us a 'developer'/'software builder'/'small tool' or over-explains backend wiring mechanics unasked instead of moving forward cleanly.\n" if is_restoration else f"7. Reject any leaked water-damage/restoration/homeowner boilerplate if unrelated to {profile['offer'][:80]}.\n")
                        + 'Return ONLY JSON: {"send_ok": true/false, "reason": "short reason", "better_reply": "optional natural warm replacement (NO brackets like [Name], NO $ figures on FIRST_TIME_ASK) or empty"}'
                    )
                    critic = await llm.generate_json(
                        critic_prompt,
                        "You are a thoughtful, high-EQ human editor. Never let a pushy, dishonest, templated, or tone-deaf email be sent.",
                    )
                    if isinstance(critic, dict) and "send_ok" in critic and not critic.get("send_ok"):
                        better = _polish_draft(str(critic.get("better_reply") or ""))
                        reason_txt = str(critic.get("reason") or "")
                        reason_low = reason_txt.lower()
                        is_hard_stop = any(tok in reason_low for tok in ("annoyed", "uninterested", "declin", "stop", "unsubscribe", "automated ai", "spam", "hostile"))

                        def _is_valid_revised(cand: str) -> bool:
                            if not cand or len(cand.split()) < 6:
                                return False
                            if any(c in cand.lower() for c in AI_CLICHE_PATTERNS):
                                return False
                            if re.search(r"\b555[-.\s]\d{4}\b|\(555\)", cand):
                                return False
                            if pricing_stage in ("FIRST_TIME_ASK", "NOT_ASKED") and intent != "ASYNC_DEAL_READY" and not allow_trial_quote and "$" in cand:
                                return False
                            if re.search(r"\[[^\]]+\]", cand):
                                return False
                            return not is_explicit_opt_out(reply_text)

                        if _is_valid_revised(better):
                            response_draft = better
                        elif not is_hard_stop and not is_explicit_opt_out(reply_text):
                            # One clean rewrite pass for style/cliche issues instead of escalating easy replies to NEEDS_HUMAN_REVIEW
                            rew = await llm.generate_json(
                                (
                                    f'PROSPECT MESSAGE: "{fresh_reply[:400]}"\n'
                                    f'PREVIOUS DRAFT: "{response_draft[:600]}"\n'
                                    f'ISSUE TO FIX: {reason_txt}\n'
                                    'Rewrite cleanly as long as needed in plain, warm human wording (zero clichés like solid process/streamline, zero brackets like [Name], zero $ figures on first ask).\n'
                                    'Return ONLY JSON: {"recommended_response": string}'
                                ),
                                "Rewrite naturally like a real founder typing a kind short note.",
                            )
                            rew_clean = _polish_draft(str((rew or {}).get("recommended_response") or ""))
                            if _is_valid_revised(rew_clean):
                                response_draft = rew_clean
                            else:
                                print(f"[ReplyAgent] 🧠 Human Critic Gate held reply: {reason_txt}")
                                intent = "NEEDS_HUMAN_REVIEW"
                                is_hot = True
                                response_draft = ""
                                attachments = []
                        else:
                            print(f"[ReplyAgent] 🧠 Human Critic Gate held reply: {reason_txt}")
                            intent = "NEEDS_HUMAN_REVIEW"
                            is_hot = True
                            response_draft = ""
                            attachments = []
                except Exception:
                    pass
            if response_draft and (
                any(c in response_draft.lower() for c in AI_CLICHE_PATTERNS)
                or bool(re.search(r"\b555[-.\s]\d{4}\b|\(555\)", response_draft))
                or bool(re.search(r"\[[^\]]+\]", response_draft))
                or (pricing_stage in ("FIRST_TIME_ASK", "NOT_ASKED") and intent != "ASYNC_DEAL_READY" and not allow_trial_quote and "$" in response_draft)
            ):
                print("[ReplyAgent] 🧠 Post-critic safety check held reply for human review.")
                intent = "NEEDS_HUMAN_REVIEW"
                is_hot = True
                response_draft = ""
                attachments = []

        confirmed_booking = bool(
            intent == "MEETING_READY"
            and re.search(
                r"\b(?:booked|scheduled\s+(?:on\s+)?calendly|calendar\s+invite|confirmed\s+(?:for|on)|see\s+you\s+(?:on|at)|locked\s+in)\b"
                r"|(?:monday|tuesday|wednesday|thursday|friday|tomorrow)\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?",
                fresh_reply,
                re.IGNORECASE,
            )
        )

        if response_draft and intent == "MEETING_READY" and (not confirmed_booking):
            # Ensure two exact prospect-timezone times appear, and NEVER inject links unless prospect demanded one
            if not explicitly_demanded_link:
                response_draft = re.sub(r"https?://(?:calendly|cal\.app|cal)\.[^\s)\]]+", "", response_draft, flags=re.IGNORECASE).strip()
            has_time_tok = bool(re.search(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b", response_draft, re.IGNORECASE))
            if not has_time_tok:
                time_sentence = f"I can connect {tz_slots['slots_phrase']} if either time works on your end."
                signoff_match = re.search(rf"(\r?\n\s*(?:(?:Thanks|Talk\s+soon|Cheers),?\s*\r?\n\s*)?(?:-\s*)?(?:{re.escape(sender_name)}|Ansh)\s*)$", response_draft, re.IGNORECASE)
                if signoff_match:
                    prefix = response_draft[:signoff_match.start()].rstrip()
                    response_draft = f"{prefix}\n\n{time_sentence}{signoff_match.group(1)}"
                else:
                    response_draft = f"{response_draft.rstrip()}\n\n{time_sentence}\n\nThanks,\n{sender_name}"

        if not response_draft and intent not in ("UNSUBSCRIBE", "OUT_OF_OFFICE", "POLITE_DECLINE", "WRONG_PERSON", "NEEDS_HUMAN_REVIEW"):
            intent = "NEEDS_HUMAN_REVIEW"
            is_hot = True

        is_money_or_purchase = is_money_or_purchase_inquiry(fresh_reply, intent=intent, pricing_stage=pricing_stage)
        stuck_multi_turn = (
            prior_agent_replies >= 6
            and intent not in ("UNSUBSCRIBE", "OUT_OF_OFFICE", "POLITE_DECLINE", "WRONG_PERSON", "ASYNC_DEAL_READY")
        )
        if stuck_multi_turn:
            intent = "NEEDS_HUMAN_REVIEW"
            is_hot = True
            response_draft = ""

        if is_money_or_purchase:
            intent = "NEEDS_HUMAN_REVIEW"
            is_hot = True
            response_draft = ""
            attachments = []
            executed_actions = []

        requires_human_handoff = bool(
            is_money_or_purchase
            or intent in ("MEETING_READY", "NEEDS_HUMAN_REVIEW")
        )

        if not dry_run:
            pass
        if dry_run:
            return {
                "dry_run": True,
                "intent": intent,
                "is_hot_lead": is_hot,
                "requires_human_handoff": requires_human_handoff,
                "is_money_or_purchase": is_money_or_purchase,
                "inbox_email": inbox_email,
                "reply_to_email": target_reply_email,
                "lead_source": lead_source,
                "executed_actions": executed_actions,
                "attachments": [a["filename"] for a in attachments],
                "response_draft": response_draft,
                "recommended_response": response_draft,
                "lead_name": lead.get("company_name"),
                "lead_email": lead.get("email"),
                "extracted_decision_maker": extracted_dm_name or dm_now,
                "reasoning": analysis.get("reasoning", ""),
            }

        conn = get_connection()
        cursor = conn.cursor()
        try:
            # Immediately cancel all future automated sequence drafts for this lead!
            cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))

            if extracted_dm_name:
                cursor.execute("UPDATE leads SET decision_maker = ? WHERE id = ?", (extracted_dm_name, lead_id))
                lead["decision_maker"] = extracted_dm_name

            # Human handoff activates STRICTLY when money/purchase/billing is involved,
            # a meeting/call was requested (MEETING_READY), or NEEDS_HUMAN_REVIEW — NEVER on routine
            # demos/Q&A/objections/free-trial signups so AI keeps conversing seamlessly at scale.
            cur_h_row = cursor.execute("SELECT status, COALESCE(human_handoff, 0) AS human_handoff FROM leads WHERE id = ?", (lead_id,)).fetchone()
            was_handoff = bool(cur_h_row and int(cur_h_row["human_handoff"] or 0) == 1)
            existing_status = (cur_h_row["status"] if cur_h_row else "") or ""

            if intent == "UNSUBSCRIBE":
                cursor.execute("UPDATE leads SET status = 'unsubscribed', human_handoff = 0 WHERE id = ?", (lead_id,))
                from database import add_to_suppression_list
                if lead.get("email"):
                    add_to_suppression_list(lead.get("email", ""), reason="prospect_unsubscribed", conn=conn)
                if target_reply_email and target_reply_email.lower() != (lead.get("email") or "").strip().lower():
                    add_to_suppression_list(target_reply_email, reason="prospect_unsubscribed", conn=conn)
            elif intent in ("POLITE_DECLINE", "WRONG_PERSON"):
                if (not was_handoff) and existing_status not in ("won", "meeting_booked", "trial_active"):
                    cursor.execute("UPDATE leads SET status = 'not_interested', human_handoff = 0 WHERE id = ?", (lead_id,))
            elif intent == "OUT_OF_OFFICE":
                if (not was_handoff) and existing_status not in ("won", "meeting_booked", "trial_active", "hot_deal_in_progress"):
                    cursor.execute("UPDATE leads SET status = 'out_of_office' WHERE id = ?", (lead_id,))
            elif intent == "MEETING_READY":
                cursor.execute(
                    "UPDATE leads SET status = ?, human_handoff = 1 WHERE id = ?",
                    ("meeting_booked" if (confirmed_booking or existing_status == "meeting_booked") else "hot_deal_in_progress", lead_id),
                )
            elif intent == "NEEDS_HUMAN_REVIEW" or is_money_or_purchase:
                cursor.execute("UPDATE leads SET status = 'hot_deal_in_progress', human_handoff = 1 WHERE id = ?", (lead_id,))
            elif intent == "ASYNC_DEAL_READY":
                trial_stat = "trial_active" if profile.get("conversion_goal") == "free_trial" else "hot_deal_in_progress"
                cursor.execute("UPDATE leads SET status = ?, human_handoff = ? WHERE id = ?", (trial_stat, 1 if was_handoff else 0, lead_id))
            else:
                if (not was_handoff) and existing_status not in ("won", "meeting_booked", "trial_active"):
                    cursor.execute("UPDATE leads SET status = 'replied', human_handoff = 0 WHERE id = ?", (lead_id,))

            action_str = ",".join(executed_actions) if executed_actions else ("TRIAL_SIGNUP_SENT" if intent == "ASYNC_DEAL_READY" else "NONE")
            stored_subject = reply_subject if (reply_subject or "").lower().startswith("re:") else (f"Re: {reply_subject}" if reply_subject else "Re: Reply Received")

            will_attempt_send = bool(
                getattr(settings, "AUTO_REPLY_ENABLED", True)
                and response_draft
                and intent not in ("UNSUBSCRIBE", "OUT_OF_OFFICE", "NEEDS_HUMAN_REVIEW")
                and (not is_money_or_purchase)
            )
            # Store body only once actually dispatched so unsent/held drafts are never mistaken for sent replies
            cursor.execute("""
            INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, reply_snippet, action_taken)
            VALUES (?, 'email', ?, ?, 99, 'replied', ?, ?)
            """, (lead_id, stored_subject, "" if will_attempt_send else "", reply_text, action_str))
            outreach_row_id = cursor.lastrowid

            conn.commit()
        finally:
            conn.close()

        if is_hot or intent in ("MEETING_READY", "ASYNC_DEAL_READY"):
            try:
                ae_deal_room.ensure_pre_call_deal_brief(
                    lead=lead,
                    intent=intent,
                    reply_text=fresh_reply,
                    thread_context=thread_context,
                    actions_taken=executed_actions,
                    profile=profile,
                )
            except Exception as deal_err:
                print(f"[ReplyAgent] AE Deal Brief notice: {deal_err}")

        conv_summary = ""
        if is_hot or intent in ("MEETING_READY", "ASYNC_DEAL_READY", "QUESTION", "OBJECTION", "ACKNOWLEDGEMENT", "NEEDS_HUMAN_REVIEW"):
            summary_steps = list(thread_lines[-6:])
            act_note = f" | Actions: {', '.join(executed_actions)}" if executed_actions else ""
            summary_steps.append(f"- Latest Prospect ({intent} from {target_reply_email}): {fresh_reply[:240]}")
            if response_draft:
                summary_steps.append(f"- Final Response{act_note}: {response_draft[:240]}")
            conv_summary = "\n".join(summary_steps)

        should_auto_send = bool(
            getattr(settings, "AUTO_REPLY_ENABLED", True)
            and response_draft
            and intent not in ("UNSUBSCRIBE", "OUT_OF_OFFICE", "NEEDS_HUMAN_REVIEW")
            and (not is_money_or_purchase)
        )
        # Notify human immediately ONLY when money/purchase is involved, a meeting was requested,
        # human review is required, OR a prospect converted onto a trial/async deal — keep routine Q&A quiet & autonomous!
        notify_all = bool(profile.get("notify_all_replies"))
        should_notify = bool(
            notify_all
            or requires_human_handoff
            or intent == "ASYNC_DEAL_READY"
            or (intent in ("MEETING_READY", "NEEDS_HUMAN_REVIEW"))
        )

        # Autonomous Auto-Reply Dispatch first, then Telegram alert confirming sent status (Zero Permission Needed)
        phone_match = re.search(r"(\+?1?[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4})", fresh_reply)
        prospect_phone = (lead.get("phone") or (phone_match.group(1) if phone_match else "")).strip()

        if should_auto_send:
            alert_ctx = None
            if should_notify:
                alert_ctx = {
                    "company_name": lead.get("company_name", "Prospective Client"),
                    "prospect_email": target_reply_email or lead.get("email", ""),
                    "prospect_phone": prospect_phone,
                    "intent": intent,
                    "prospect_reply": fresh_reply,
                    "recommended_reply": response_draft,
                    "website": lead.get("website", ""),
                    "location": lead.get("location", ""),
                    "inbox_email": inbox_email,
                    "lead_source": lead_source,
                    "conversation_summary": conv_summary,
                    "actions_taken": executed_actions,
                    "dedup_key": message_id or f"reply_{lead_id}_{hash(fresh_reply[:200])}",
                }
            self._spawn_bg(
                self._auto_dispatch_reply(
                    lead,
                    response_draft,
                    attachments=attachments,
                    outreach_row_id=outreach_row_id,
                    hot_alert_ctx=alert_ctx,
                    reply_to_email=target_reply_email,
                    inbound_message_id=message_id,
                    inbound_subject=reply_subject,
                    receiving_inbox=inbox_email,
                    allow_handoff_confirm=requires_human_handoff,
                )
            )
        elif should_notify and (notify_all or is_hot or intent == "NEEDS_HUMAN_REVIEW"):
            from core.notifier import notifier
            self._spawn_bg(notifier.dispatch_hot_lead_alert(
                company_name=lead.get("company_name", "Prospective Client"),
                prospect_email=target_reply_email or lead.get("email", ""),
                prospect_phone=prospect_phone,
                intent=intent,
                prospect_reply=fresh_reply,
                recommended_reply=response_draft,
                website=lead.get("website", ""),
                location=lead.get("location", ""),
                inbox_email=inbox_email,
                lead_source=lead_source,
                conversation_summary=conv_summary,
                actions_taken=executed_actions,
                dedup_key=message_id or f"review_{lead_id}_{hash(fresh_reply[:200])}",
                auto_replied=False,
            ))

        return {
            "intent": intent,
            "is_hot_lead": is_hot,
            "inbox_email": inbox_email,
            "reply_to_email": target_reply_email,
            "lead_source": lead_source,
            "executed_actions": executed_actions,
            "attachments": [a["filename"] for a in attachments],
            "response_draft": response_draft,
            "recommended_response": response_draft,
            "lead_name": lead.get("company_name"),
            "lead_email": lead.get("email")
        }

    def _resolve_reply_thread_context(
        self,
        lead: Dict[str, Any],
        inbound_message_id: str = "",
        inbound_subject: str = "",
        receiving_inbox: str = "",
        allow_handoff_confirm: bool = False,
    ):
        """Looks up exact thread subject, Message-ID, and sending account so replies land cleanly in the same Gmail thread."""
        account_id = lead.get("assigned_account_id")
        lead_id = lead.get("id")
        orig_subject = (inbound_subject or "").strip() or None
        orig_msg_id = (inbound_message_id or "").strip() or None

        if receiving_inbox or lead_id is not None:
            conn = get_connection()
            cursor = conn.cursor()
            try:
                if receiving_inbox:
                    acc_row = cursor.execute(
                        "SELECT id FROM email_accounts WHERE LOWER(TRIM(email)) = LOWER(TRIM(?)) LIMIT 1",
                        (receiving_inbox,),
                    ).fetchone()
                    if acc_row:
                        account_id = acc_row["id"]
                if lead_id is not None:
                    orig = cursor.execute("""
                        SELECT subject, message_id, account_id
                        FROM outreach
                        WHERE lead_id = ? AND status = 'sent' AND subject IS NOT NULL AND subject != ''
                        ORDER BY sequence_step DESC, sent_at DESC, id DESC
                        LIMIT 1
                    """, (lead_id,)).fetchone()
                    if orig:
                        if not orig_subject:
                            orig_subject = orig["subject"]
                        if not orig_msg_id:
                            orig_msg_id = orig["message_id"]
                        if not account_id and orig["account_id"]:
                            account_id = orig["account_id"]
            finally:
                conn.close()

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
        reply_to_email: str = "",
        inbound_message_id: str = "",
        inbound_subject: str = "",
        receiving_inbox: str = "",
        allow_handoff_confirm: bool = False,
    ):
        """Autonomously dispatches the drafted response + created resources via the exact Gmail thread, then notifies."""
        res: Dict[str, Any] = {"success": False, "error": "Unknown error"}
        try:
            from core.safe_mailer import safe_mailer
            to_email = (reply_to_email or lead.get("email") or "").strip()
            subject, orig_msg_id, account_id = self._resolve_reply_thread_context(
                lead,
                inbound_message_id=inbound_message_id,
                inbound_subject=inbound_subject,
                receiving_inbox=receiving_inbox,
            )

            from core.campaign_profile import resolve_profile_for_lead
            prof_disp = resolve_profile_for_lead(lead)
            # Responsive 4s stagger so same-day replies land fast while remaining human
            await asyncio.sleep(4)
            res = await safe_mailer.send_plain_email(
                to_email=to_email,
                subject=subject,
                body=reply_body,
                in_reply_to=orig_msg_id,
                preferred_account_id=account_id,
                attachments=attachments,
                is_reply=True,
                allow_human_handoff=allow_handoff_confirm,
                allowed_account_ids=prof_disp["allowed_account_ids"],
                account_tag=prof_disp["account_tag"],
                allow_shared_fallback=not bool(prof_disp["strategy"].get("strict_inbox_isolation")),
            )
            if not res.get("success") and outreach_row_id:
                try:
                    c_fail = get_connection()
                    c_fail.execute(
                        "UPDATE outreach SET error_message = ?, action_taken = 'REPLY_DISPATCH_HELD' WHERE id = ?",
                        (str(res.get("error") or "Reply dispatch held")[:220], outreach_row_id),
                    )
                    c_fail.commit()
                    c_fail.close()
                except Exception:
                    pass
            elif res.get("success") and outreach_row_id:
                try:
                    conn = get_connection()
                    conn.execute(
                        """
                        UPDATE outreach
                        SET account_id = COALESCE(account_id, ?),
                            subject = ?,
                            body = ?,
                            message_id = ?,
                            sent_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (res.get("account_id") or account_id, subject, reply_body, res.get("message_id"), outreach_row_id),
                    )
                    row_act = conn.execute("SELECT action_taken FROM outreach WHERE id = ?", (outreach_row_id,)).fetchone()
                    if row_act and "TRIAL" in str(row_act["action_taken"] or ""):
                        conn.execute(
                            "UPDATE leads SET human_last_outbound_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (lead["id"],),
                        )
                    conn.commit()
                    conn.close()
                except Exception as db_err:
                    print(f"[ReplyAgent] Outreach telemetry update notice: {db_err}")
            print(f"[ReplyAgent] 🚀 Human reply dispatched to {to_email} (Account ID: {res.get('account_id') or account_id}, Attachments: {len(attachments or [])}, Result: {res.get('success')})")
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

    async def follow_up_stalled_warm_prospects(self, max_per_sweep: int = 15) -> Dict[str, Any]:
        """
        Autonomous Warm Closer Sweep:
        Gently follows up (at +48h and +120h, max 2 nudges) with engaged prospects who
        already replied positively ('replied' / 'hot_deal_in_progress', human_handoff=0)
        but haven't completed booking/trial signup yet. Stops immediately if prospect
        books, pays, opts out, or reaches human_handoff=1.
        """
        from core.safe_mailer import safe_mailer
        from core.campaign_profile import resolve_profile_for_lead
        from core.clean_copywriter import _safe_first_name, _safe_company_greeting, _normalize_company_label

        conn = get_connection()
        try:
            rows = conn.execute(
                """
                SELECT l.*, c.name AS campaign_name, c.offer_description, c.icp_description, c.strategy_json,
                       (SELECT MAX(o_s.sent_at) FROM outreach o_s WHERE o_s.lead_id = l.id AND o_s.sequence_step = 99 AND o_s.status = 'sent' AND COALESCE(o_s.is_warmup, 0) = 0) AS last_reply_out_at,
                       (SELECT COUNT(*) FROM outreach o_n WHERE o_n.lead_id = l.id AND o_n.action_taken IN ('WARM_CLOSER_NUDGE_1', 'WARM_CLOSER_NUDGE_2')) AS nudge_count
                FROM leads l
                JOIN campaigns c ON c.id = l.campaign_id
                WHERE l.status IN ('replied', 'hot_deal_in_progress')
                  AND COALESCE(l.human_handoff, 0) = 0
                  AND c.status = 'active'
                  AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
                  AND NOT EXISTS (
                      SELECT 1 FROM processed_inbox_messages pm
                      WHERE LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(l.email))
                        AND COALESCE(pm.detected_intent, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE', 'UNSUBSCRIBE', 'NOT_INTERESTED')
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM outreach o_bad
                      WHERE o_bad.lead_id = l.id AND o_bad.sequence_step = 99
                        AND COALESCE(o_bad.action_taken, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE', 'OPT_OUT_CONFIRMED', 'WARM_DECLINE_SILENT')
                  )
                ORDER BY l.id DESC
                LIMIT ?
                """,
                (max(1, min(50, int(max_per_sweep or 15))),),
            ).fetchall()
            candidates = [dict(r) for r in rows]
        finally:
            conn.close()

        nudged = 0
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        for lead in candidates:
            n_done = int(lead.get("nudge_count") or 0)
            if n_done >= 2:
                continue
            last_out = lead.get("last_reply_out_at")
            if not last_out:
                continue
            try:
                dt_last = datetime.fromisoformat(str(last_out).replace("Z", "+00:00"))
                if dt_last.tzinfo is not None:
                    dt_last = dt_last.astimezone(timezone.utc).replace(tzinfo=None)
            except Exception:
                continue

            hrs_wait = (now_utc - dt_last).total_seconds() / 3600.0
            req_hrs = 48.0 if n_done == 0 else 72.0
            if hrs_wait < req_hrs:
                continue

            prof = resolve_profile_for_lead(lead)
            sender_name = prof["sender_name"]
            co = _normalize_company_label(lead.get("company_name") or "") or "your team"
            fn = _safe_first_name(lead.get("decision_maker"), company_name=co)
            greet = _safe_company_greeting(co, fn)
            offer_short = (prof.get("offer") or "the walkthrough").strip()[:100]

            if n_done == 0:
                if prof["is_restoration"]:
                    preview_base = (getattr(settings, "PORTAL_PREVIEW_BASE_URL", "") or "https://athens-plum.vercel.app").strip()
                    nudge_body = (
                        f"{greet}\n\n"
                        f"Wanted to check back once in case the preview got buried ({preview_base}) — did everything load clearly on your end, or want anything tweaked for {co}?\n\n"
                        f"- {sender_name}"
                    )
                else:
                    nudge_body = (
                        f"{greet}\n\n"
                        f"Checking back briefly on {offer_short} — happy to share a quick slot or walk through details whenever works for {co}.\n\n"
                        f"- {sender_name}"
                    )
                tag = "WARM_CLOSER_NUDGE_1"
            else:
                nudge_body = (
                    f"{greet}\n\n"
                    f"Last quick check so I don't clutter your inbox — worth moving forward with {co} this week, or check back next month?\n\n"
                    f"- {sender_name}"
                )
                tag = "WARM_CLOSER_NUDGE_2"

            subj, orig_mid, acc_id = self._resolve_reply_thread_context(lead)
            send_res = await safe_mailer.send_plain_email(
                to_email=lead["email"],
                subject=subj,
                body=nudge_body,
                in_reply_to=orig_mid,
                preferred_account_id=acc_id,
                is_reply=True,
                allowed_account_ids=prof["allowed_account_ids"],
                account_tag=prof["account_tag"],
                allow_shared_fallback=not bool(prof["strategy"].get("strict_inbox_isolation")),
            )
            if send_res.get("success"):
                c_w = get_connection()
                try:
                    c_w.execute(
                        """
                        INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, action_taken, message_id, sent_at)
                        VALUES (?, ?, 'email', ?, ?, 99, 'sent', ?, ?, CURRENT_TIMESTAMP)
                        """,
                        (lead["id"], send_res.get("account_id") or acc_id, subj, nudge_body, tag, send_res.get("message_id")),
                    )
                    c_w.commit()
                finally:
                    c_w.close()
                nudged += 1

        return {"checked": len(candidates), "nudged": nudged}

reply_agent = ReplyAgent()
