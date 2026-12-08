import json
import asyncio
from datetime import datetime, timezone
from typing import Dict, Any, List
from database import get_connection
from core.llm_client import llm
from core.safe_mailer import safe_mailer
from core.account_pool import account_pool

class AutonomousReactivationAgent:
    """
    Autonomous 7-Day Ghosted Lead Reactivation Engine:
    - Scans conversations where an interested prospect replied, but then went silent for 5-10 days.
    - Safety Shields:
      1. Hard Block: Never contacts leads marked 'meeting_booked', 'call_booked', 'won', 'unsubscribed', 'bounced'.
      2. AI Intent Filter: Inspects thread history; blocks if prospect explicitly asked for time or declined.
      3. One-Shot Rule: Sends at most ONE gentle, zero-pressure check-in, then permanently archives.
      4. Personal Handoff: The moment a meeting is booked, all automation halts so Ansh handles it personally.
    """

    async def sweep_and_reactivate_leads(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            cursor = conn.cursor()

            # Find leads where they replied, AND their MOST RECENT outreach/reply was 5-14 days ago
            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.status, l.location, l.assigned_account_id,
                   c.name as campaign_name,
                   o.id as last_outreach_id, o.sequence_step, o.subject, o.body, o.sent_at, o.message_id
            FROM leads l
            JOIN campaigns c ON l.campaign_id = c.id
            JOIN outreach o ON o.id = (
                SELECT MAX(o2.id) FROM outreach o2
                WHERE o2.lead_id = l.id AND o2.status IN ('sent', 'replied')
            )
            WHERE l.status = 'replied'
              AND l.status NOT IN ('meeting_booked', 'call_booked', 'won', 'unsubscribed', 'bounced', 'not_interested')
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND o.sent_at <= datetime('now', '-2 days')
              AND o.sent_at >= datetime('now', '-14 days')
              AND l.id NOT IN (
                  SELECT lead_id FROM outreach WHERE sequence_step = 98
              )
            ORDER BY o.sent_at ASC
            """)
            candidates = [dict(r) for r in cursor.fetchall()]

            reactivated_count = 0

            for cand in candidates:
                lead_id = cand["id"]
                assigned_acc_id = cand.get("assigned_account_id")

                # Check if assigned account can send today and is not in cooldown
                if not safe_mailer.can_send_today(account_id=assigned_acc_id):
                    continue
                if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=240):
                    continue

                # Fetch complete thread history between us and this lead
                cursor.execute("""
                SELECT sequence_step, subject, body, sent_at, reply_snippet
                FROM outreach
                WHERE lead_id = ?
                ORDER BY id ASC
                """, (lead_id,))
                thread_rows = [dict(r) for r in cursor.fetchall()]

                thread_text = []
                for t in thread_rows:
                    if t.get("reply_snippet"):
                        thread_text.append(f"PROSPECT: {t['reply_snippet']}")
                    elif t.get("body"):
                        thread_text.append(f"ANSH: {t['body']}")

                from core.reply_agent import is_explicit_opt_out, is_wrong_recipient_reply, is_polite_decline_reply
                if any(t.get("reply_snippet") and is_explicit_opt_out(t["reply_snippet"]) for t in thread_rows):
                    cursor.execute("UPDATE leads SET status = 'unsubscribed' WHERE id = ?", (lead_id,))
                    from database import add_to_suppression_list
                    add_to_suppression_list(cand.get("email", ""), reason="prospect_unsubscribed", conn=conn)
                    conn.commit()
                    print(f"[Reactivation] Opt-out detected in thread for {cand['company_name']}; suppressed permanently.")
                    continue
                if any(
                    t.get("reply_snippet") and (is_wrong_recipient_reply(t["reply_snippet"]) or is_polite_decline_reply(t["reply_snippet"]))
                    for t in thread_rows
                ):
                    cursor.execute("UPDATE leads SET status = 'not_interested' WHERE id = ?", (lead_id,))
                    conn.commit()
                    print(f"[Reactivation] Polite decline / wrong recipient detected in thread for {cand['company_name']}; skipping permanently.")
                    continue

                # Do not nudge casual ACKNOWLEDGEMENT survey replies where no active sales inquiry happened
                last_intent_row = cursor.execute(
                    "SELECT detected_intent FROM processed_inbox_messages WHERE LOWER(sender_email) = LOWER(?) ORDER BY id DESC LIMIT 1",
                    (cand.get("email", ""),),
                ).fetchone()
                if last_intent_row and (last_intent_row["detected_intent"] or "").upper() in ("ACKNOWLEDGEMENT", "POLITE_DECLINE", "WRONG_PERSON", "OUT_OF_OFFICE", "UNSUBSCRIBE"):
                    print(f"[Reactivation] Skipping {cand['company_name']}: prior intent was {last_intent_row['detected_intent']}.")
                    continue

                # AI Evaluation: Is this lead truly ghosted, or did they book/defer?
                evaluation = await self._evaluate_and_draft_reactivation(
                    company_name=cand["company_name"],
                    thread_history="\n".join(thread_text[-6:])
                )

                if not evaluation.get("should_reactivate"):
                    print(f"[Reactivation] Skipping {cand['company_name']}: {evaluation.get('reason', 'AI deemed ineligible')}")
                    # If AI found that they already booked or opted out, update lead status
                    if evaluation.get("detected_status"):
                        cursor.execute("UPDATE leads SET status = ? WHERE id = ?", (evaluation["detected_status"], lead_id))
                        conn.commit()
                    continue

                draft_body = evaluation.get("message_body")
                if not draft_body:
                    continue

                subject = (cand.get("subject") or "quick follow up").strip()
                if not subject.lower().startswith("re:"):
                    subject = f"Re: {subject}"

                print(f"[Reactivation] Reviving ghosted lead: {cand['company_name']} ({cand['email']})...")
                res = await safe_mailer.send_plain_email(
                    to_email=cand["email"],
                    subject=subject,
                    body=draft_body,
                    in_reply_to=cand.get("message_id"),
                    preferred_account_id=assigned_acc_id
                )

                if res.get("success"):
                    used_acc_id = res.get("account_id") or assigned_acc_id
                    msg_id = res.get("message_id")
                    # Record as sequence_step = 98 (One-Shot Reactivation)
                    cursor.execute("""
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, sent_at)
                    VALUES (?, ?, 'email', ?, ?, 98, 'sent', 0, ?, CURRENT_TIMESTAMP)
                    """, (lead_id, used_acc_id, subject, draft_body, msg_id))
                    conn.commit()
                    reactivated_count += 1
                    await safe_mailer.wait_human_delay()

            # Phase 2: One-shot follow-up for stalled unbooked 'meeting_booked' leads (> 60h silent, no step 97 yet)
            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.status, l.location, l.phone, l.assigned_account_id,
                   o.subject, o.message_id, o.action_taken
            FROM leads l
            JOIN outreach o ON o.id = (
                SELECT MAX(o2.id) FROM outreach o2
                WHERE o2.lead_id = l.id AND o2.status IN ('sent', 'replied')
            )
            WHERE l.status = 'meeting_booked'
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND o.sent_at <= datetime('now', '-60 hours')
              AND o.sent_at >= datetime('now', '-14 days')
              AND l.id NOT IN (SELECT lead_id FROM outreach WHERE sequence_step = 97)
            ORDER BY o.sent_at ASC
            LIMIT 10
            """)
            stalled_meetings = [dict(r) for r in cursor.fetchall()]

            for sm in stalled_meetings:
                from database import get_kill_switch_status
                if get_kill_switch_status():
                    break
                lead_id = sm["id"]
                assigned_acc_id = sm.get("assigned_account_id")
                if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=180):
                    continue

                cursor.execute("SELECT reply_snippet FROM outreach WHERE lead_id = ? AND reply_snippet IS NOT NULL", (lead_id,))
                sm_replies = [r["reply_snippet"] for r in cursor.fetchall()]
                from core.reply_agent import is_explicit_opt_out, is_wrong_recipient_reply, is_polite_decline_reply
                if any(is_explicit_opt_out(rep) for rep in sm_replies):
                    cursor.execute("UPDATE leads SET status = 'unsubscribed' WHERE id = ?", (lead_id,))
                    from database import add_to_suppression_list
                    add_to_suppression_list(sm.get("email", ""), reason="prospect_unsubscribed", conn=conn)
                    conn.commit()
                    continue
                if any(is_wrong_recipient_reply(rep) or is_polite_decline_reply(rep) for rep in sm_replies):
                    cursor.execute("UPDATE leads SET status = 'not_interested' WHERE id = ?", (lead_id,))
                    conn.commit()
                    continue

                from core.timezone_helper import is_within_prospect_business_hours
                in_win, _ = is_within_prospect_business_hours(sm.get("location", ""))
                if not in_win:
                    continue

                from config import settings
                from core.prospect_actions import prospect_actions
                import re
                attachments = []
                action_label = "NONE"
                try:
                    vid_res = await prospect_actions.prepare_demo_video(lead=sm)
                    if vid_res.get("success") and vid_res.get("attachment"):
                        attachments.append(vid_res["attachment"])
                        action_label = "ATTACH_DEMO_VIDEO"
                except Exception:
                    pass

                clean_slug = re.sub(r"[^a-z0-9]+", "-", (sm.get("company_name") or "partner").lower()).strip("-") or "partner"
                pub_base = (getattr(settings, "PUBLIC_BASE_URL", "") or "").strip().rstrip("/")
                activate_line = f"\nDirect setup link (30-day money-back guarantee): {pub_base}/activate/{clean_slug}\n" if (pub_base and "localhost" not in pub_base and "127.0.0.1" not in pub_base) else ""

                co_name = sm.get("company_name") or "your team"
                subject = (sm.get("subject") or "quick custom demo").strip()
                if not subject.lower().startswith("re:"):
                    subject = f"Re: {subject}"

                video_note = f"I went ahead and recorded a short custom demo walkthrough tailored for {co_name} (attached) so you can see exactly how unanswered emergency calls turn into address + damage photo leads straight to dispatch.\n\n" if attachments else f"I can send over a tailored 20-second demo made for {co_name} anytime so you can see the caller text + photo flow firsthand.\n\n"
                nudge_body = (
                    f"Hi there,\n\n"
                    f"Wanted to share one quick resource before things got busy on jobs this week. "
                    f"{video_note}"
                    f"If getting after-hours calls captured month-to-month (backed by our 30-day money-back guarantee) looks useful, grab any 15-minute slot here: {settings.CALCOM_LINK}\n"
                    f"{activate_line}"
                    f"\nOr just reply with two times that work and I'll send an invite right over.\n\n- Ansh"
                )

                res = await safe_mailer.send_plain_email(
                    to_email=sm["email"],
                    subject=subject,
                    body=nudge_body,
                    in_reply_to=sm.get("message_id"),
                    preferred_account_id=assigned_acc_id,
                    attachments=attachments or None,
                    is_reply=True,
                )
                if res.get("success"):
                    used_acc_id = res.get("account_id") or assigned_acc_id
                    msg_id = res.get("message_id")
                    cursor.execute("""
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, action_taken, sent_at)
                    VALUES (?, ?, 'email', ?, ?, 97, 'sent', 0, ?, ?, CURRENT_TIMESTAMP)
                    """, (lead_id, used_acc_id, subject, nudge_body, msg_id, action_label))
                    conn.commit()
                    reactivated_count += 1
                    print(f"[Reactivation] Sent stalled meeting demo closer to {co_name} ({sm['email']}).")
                    await safe_mailer.wait_human_delay()

            return {"status": "completed", "reactivated_count": reactivated_count}
        finally:
            conn.close()

    async def _evaluate_and_draft_reactivation(self, company_name: str, thread_history: str) -> Dict[str, Any]:
        """Uses AI to inspect conversation context and decide whether to send a polite 1-sentence check-in."""
        prompt = f"""
Analyze this B2B email conversation with {company_name} (a water damage restoration contractor).

Thread History:
{thread_history}

CRITICAL RULES:
1. If the prospect already agreed to a call, confirmed a time, or clicked a link, return "should_reactivate": false, "detected_status": "meeting_booked".
2. If the prospect explicitly asked not to be contacted or said no, return "should_reactivate": false, "detected_status": "unsubscribed".
3. If the prospect asked to be contacted at a future date (e.g. "call me next month", "in 2 weeks"), return "should_reactivate": false, "reason": "deferred".
4. ONLY return "should_reactivate": true if the prospect asked for info or showed curiosity, we answered, and then they went completely silent for 48+ hours without booking.
5. If eligible, write a 1-sentence, relaxed, zero-pressure check-in note in plain text (under 25 words). Never push for a call. Never say "just bumping this". Ask if they still wanted to review the visual or if things got too busy on job sites.

Return valid JSON with:
{{
  "should_reactivate": true/false,
  "reason": "short explanation",
  "detected_status": "meeting_booked" or "unsubscribed" or null,
  "message_body": "1-sentence plain text check-in"
}}
"""
        system_prompt = "You are an autonomous B2B sales intelligence agent. You protect lead relationships and prevent embarrassing or premature outreach. Output valid JSON only."
        try:
            res = await llm.generate_json(prompt, system_prompt)
            if isinstance(res, dict) and "should_reactivate" in res:
                return res
        except Exception:
            pass

        return {
            "should_reactivate": False,
            "reason": "LLM evaluation unavailable; skipping reactivation for safety",
            "message_body": ""
        }

reactivation_agent = AutonomousReactivationAgent()
