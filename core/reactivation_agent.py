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

            # Find leads where they replied, AND their MOST RECENT outreach/reply was 2-14 days ago
            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.status, l.location, l.assigned_account_id, l.campaign_id,
                   c.name as campaign_name, c.offer_description, c.icp_description, c.strategy_json,
                   o.id as last_outreach_id, o.sequence_step, o.subject, o.body, o.sent_at, o.message_id
            FROM leads l
            JOIN campaigns c ON l.campaign_id = c.id
            JOIN outreach o ON o.id = (
                SELECT MAX(o2.id) FROM outreach o2
                WHERE o2.lead_id = l.id AND o2.status IN ('sent', 'replied')
            )
            WHERE l.status = 'replied'
              AND c.status = 'active'
              AND COALESCE(l.human_handoff, 0) = 0
              AND l.status NOT IN ('meeting_booked', 'call_booked', 'won', 'unsubscribed', 'bounced', 'not_interested')
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND COALESCE(o.sent_at, o.created_at) <= datetime('now', '-2 days')
              AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-14 days')
              AND l.id NOT IN (
                  SELECT lead_id FROM outreach WHERE lead_id IS NOT NULL AND sequence_step = 98
              )
            ORDER BY COALESCE(o.sent_at, o.created_at) ASC
            """)
            candidates = [dict(r) for r in cursor.fetchall()]

            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.status, l.location, l.phone, l.assigned_account_id, l.campaign_id,
                   c.name as campaign_name, c.offer_description, c.icp_description, c.strategy_json,
                   o.subject, o.message_id, o.action_taken
            FROM leads l
            JOIN campaigns c ON l.campaign_id = c.id
            JOIN outreach o ON o.id = (
                SELECT MAX(o2.id) FROM outreach o2
                WHERE o2.lead_id = l.id AND o2.status IN ('sent', 'replied')
            )
            WHERE l.status = 'hot_deal_in_progress'
              AND c.status = 'active'
              AND COALESCE(l.human_handoff, 0) = 0
              AND COALESCE(l.human_followup_count, 0) = 0
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND COALESCE(o.sent_at, o.created_at) <= datetime('now', '-48 hours')
              AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-14 days')
              AND l.id NOT IN (SELECT lead_id FROM outreach WHERE lead_id IS NOT NULL AND (sequence_step = 97 OR action_taken IN ('HUMAN_GMAIL_SENT', 'MANUAL_REPLY')))
            ORDER BY COALESCE(o.sent_at, o.created_at) ASC
            LIMIT 10
            """)
            stalled_meetings = [dict(r) for r in cursor.fetchall()]

            # Phase 3: Re-queue verified out_of_office leads cleanly after 6 days across both IMAP and outreach logs
            cursor.execute("""
                SELECT l.id,
                       l.campaign_id,
                       (
                           SELECT MAX(o2.sequence_step) FROM outreach o2
                           WHERE o2.lead_id = l.id AND o2.status = 'sent' AND o2.sequence_step BETWEEN 1 AND 5
                       ) AS max_cold_step
                FROM leads l
                JOIN campaigns c ON l.campaign_id = c.id
                WHERE l.status = 'out_of_office'
                  AND c.status = 'active'
                  AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
                  AND COALESCE(
                      (SELECT MAX(pm.processed_at) FROM processed_inbox_messages pm
                       WHERE pm.detected_intent = 'OUT_OF_OFFICE' AND LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(l.email))),
                      (SELECT MAX(COALESCE(o3.sent_at, o3.created_at)) FROM outreach o3
                       WHERE o3.lead_id = l.id AND o3.status = 'replied')
                  ) <= datetime('now', '-6 days')
            """)
            ooo_rows = cursor.fetchall()
            from core.campaign_profile import resolve_profile_for_lead
            for ooo_r in ooo_rows:
                step_done = int(ooo_r["max_cold_step"] or 0)
                prof_ooo = resolve_profile_for_lead({"campaign_id": ooo_r["campaign_id"]}, campaign_id=ooo_r["campaign_id"])
                if step_done < prof_ooo["max_cold_touches"]:
                    new_st = "contacted" if step_done >= 1 else "ready_for_outreach"
                    cursor.execute("UPDATE leads SET status = ? WHERE id = ?", (new_st, ooo_r["id"]))
            if ooo_rows:
                conn.commit()
        finally:
            conn.close()

        reactivated_count = 0

        for cand in candidates:
            lead_id = cand["id"]
            assigned_acc_id = cand.get("assigned_account_id")

            if not safe_mailer.can_send_today(account_id=assigned_acc_id):
                continue
            if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=240):
                continue

            c_r = get_connection()
            try:
                cur_r = c_r.cursor()
                cur_r.execute("""
                SELECT sequence_step, subject, body, sent_at, reply_snippet
                FROM outreach
                WHERE lead_id = ?
                ORDER BY id ASC
                """, (lead_id,))
                thread_rows = [dict(r) for r in cur_r.fetchall()]

                last_intent_row = cur_r.execute(
                    """
                    SELECT pm.detected_intent FROM processed_inbox_messages pm
                    WHERE (
                        LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(?))
                        OR EXISTS (
                            SELECT 1 FROM outreach o2
                            WHERE o2.lead_id = ? AND LOWER(TRIM(o2.message_id)) = LOWER(TRIM(pm.message_id))
                        )
                        OR (
                            pm.account_id = ?
                            AND EXISTS (
                                SELECT 1 FROM outreach o3
                                WHERE o3.lead_id = ?
                                  AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o3.subject,''), 'Re: ', ''), 're: ', ''))) =
                                      LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject,''), 'Re: ', ''), 're: ', '')))
                            )
                        )
                    )
                    ORDER BY pm.id DESC LIMIT 1
                    """,
                    (cand.get("email", ""), lead_id, assigned_acc_id, lead_id),
                ).fetchone()
            finally:
                c_r.close()

            thread_text = []
            for t in thread_rows:
                if t.get("reply_snippet"):
                    thread_text.append(f"PROSPECT: {t['reply_snippet']}")
                elif t.get("body"):
                    thread_text.append(f"ANSH: {t['body']}")

            from core.reply_agent import is_explicit_opt_out, is_wrong_recipient_reply, is_polite_decline_reply
            if any(t.get("reply_snippet") and is_explicit_opt_out(t["reply_snippet"]) for t in thread_rows):
                c_u = get_connection()
                try:
                    c_u.execute("UPDATE leads SET status = 'unsubscribed' WHERE id = ?", (lead_id,))
                    from database import add_to_suppression_list
                    add_to_suppression_list(cand.get("email", ""), reason="prospect_unsubscribed", conn=c_u)
                    c_u.commit()
                finally:
                    c_u.close()
                print(f"[Reactivation] Opt-out detected in thread for {cand['company_name']}; suppressed permanently.")
                continue
            if any(
                t.get("reply_snippet") and (is_wrong_recipient_reply(t["reply_snippet"]) or is_polite_decline_reply(t["reply_snippet"]))
                for t in thread_rows
            ):
                c_u = get_connection()
                try:
                    c_u.execute("UPDATE leads SET status = 'not_interested' WHERE id = ?", (lead_id,))
                    c_u.commit()
                finally:
                    c_u.close()
                print(f"[Reactivation] Polite decline / wrong recipient detected in thread for {cand['company_name']}; skipping permanently.")
                continue

            if last_intent_row and (last_intent_row["detected_intent"] or "").upper() in ("POLITE_DECLINE", "WRONG_PERSON", "OUT_OF_OFFICE", "UNSUBSCRIBE"):
                print(f"[Reactivation] Skipping {cand['company_name']}: prior intent was {last_intent_row['detected_intent']}.")
                continue

            from core.campaign_profile import resolve_campaign_profile
            from core.timezone_helper import is_within_prospect_business_hours
            prof_c = resolve_campaign_profile(
                campaign_id=cand.get("campaign_id"),
                icp=cand.get("icp_description") or "",
                offer=cand.get("offer_description") or "",
                name=cand.get("campaign_name") or "",
                location=cand.get("location") or "",
                strategy_json=cand.get("strategy_json"),
            )
            in_win_c, _ = is_within_prospect_business_hours(
                cand.get("location", ""),
                allow_sundays=prof_c["allow_sundays"],
            )
            if not in_win_c:
                continue

            evaluation = await self._evaluate_and_draft_reactivation(
                company_name=cand["company_name"],
                thread_history="\n".join(thread_text[-6:]),
                profile=prof_c,
            )

            if not evaluation.get("should_reactivate"):
                print(f"[Reactivation] Skipping {cand['company_name']}: {evaluation.get('reason', 'AI deemed ineligible')}")
                det_st = str(evaluation.get("detected_status") or "").strip().lower()
                if det_st in ("unsubscribed", "not_interested", "meeting_booked", "won"):
                    c_u = get_connection()
                    try:
                        if det_st == "meeting_booked":
                            c_u.execute("UPDATE leads SET status = 'meeting_booked', human_handoff = 1 WHERE id = ?", (lead_id,))
                        else:
                            c_u.execute("UPDATE leads SET status = ? WHERE id = ?", (det_st, lead_id))
                        if det_st == "unsubscribed" and cand.get("email"):
                            from database import add_to_suppression_list
                            add_to_suppression_list(cand["email"], reason="reactivation_detected_unsubscribe", conn=c_u)
                        c_u.commit()
                    finally:
                        c_u.close()
                continue

            draft_body = evaluation.get("message_body")
            if not draft_body:
                continue

            subject = (cand.get("subject") or "quick follow up").strip()
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"

            from core.sales_qa_gate import sales_qa_gate
            subject, draft_body, qa_rep = await sales_qa_gate.ensure_send_ready(
                subject,
                draft_body,
                step=4,
                company_name=cand["company_name"],
                sender_name=prof_c["sender_name"],
                mode=prof_c["mode"],
                offer=prof_c["offer"],
                icp=prof_c["icp"],
            )
            if not qa_rep.get("passed"):
                continue

            print(f"[Reactivation] Reviving ghosted lead: {cand['company_name']} ({cand['email']})...")
            res = await safe_mailer.send_plain_email(
                to_email=cand["email"],
                subject=subject,
                body=draft_body,
                in_reply_to=cand.get("message_id"),
                preferred_account_id=assigned_acc_id,
                allowed_account_ids=prof_c["allowed_account_ids"],
                account_tag=prof_c["account_tag"],
                allow_shared_fallback=not bool(prof_c["strategy"].get("strict_inbox_isolation")),
            )

            if res.get("success"):
                used_acc_id = res.get("account_id") or assigned_acc_id
                msg_id = res.get("message_id")
                c_u = get_connection()
                try:
                    c_u.execute("""
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, sent_at)
                    VALUES (?, ?, 'email', ?, ?, 98, 'sent', 0, ?, CURRENT_TIMESTAMP)
                    """, (lead_id, used_acc_id, subject, draft_body, msg_id))
                    c_u.commit()
                finally:
                    c_u.close()
                reactivated_count += 1
                await safe_mailer.wait_human_delay()

        for sm in stalled_meetings:
            from database import get_kill_switch_status
            if get_kill_switch_status():
                break
            lead_id = sm["id"]
            assigned_acc_id = sm.get("assigned_account_id")
            if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=180):
                continue

            c_r = get_connection()
            try:
                sm_replies = [r["reply_snippet"] for r in c_r.execute(
                    "SELECT reply_snippet FROM outreach WHERE lead_id = ? AND reply_snippet IS NOT NULL", (lead_id,)
                ).fetchall()]
            finally:
                c_r.close()

            from core.reply_agent import is_explicit_opt_out, is_wrong_recipient_reply, is_polite_decline_reply
            import re as _re
            if any(
                rep and _re.search(r"\b(?:booked|scheduled\s+(?:on\s+)?calendly|calendar\s+invite|confirmed\s+(?:for|on)|see\s+you\s+(?:on|at)|locked\s+in)\b", rep, _re.IGNORECASE)
                for rep in sm_replies
            ):
                continue
            if any(is_explicit_opt_out(rep) for rep in sm_replies):
                c_u = get_connection()
                try:
                    c_u.execute("UPDATE leads SET status = 'unsubscribed' WHERE id = ?", (lead_id,))
                    from database import add_to_suppression_list
                    add_to_suppression_list(sm.get("email", ""), reason="prospect_unsubscribed", conn=c_u)
                    c_u.commit()
                finally:
                    c_u.close()
                continue
            if any(is_wrong_recipient_reply(rep) or is_polite_decline_reply(rep) for rep in sm_replies):
                c_u = get_connection()
                try:
                    c_u.execute("UPDATE leads SET status = 'not_interested' WHERE id = ?", (lead_id,))
                    c_u.commit()
                finally:
                    c_u.close()
                continue

            from core.campaign_profile import resolve_campaign_profile
            from core.timezone_helper import is_within_prospect_business_hours
            prof_sm = resolve_campaign_profile(
                campaign_id=sm.get("campaign_id"),
                icp=sm.get("icp_description") or "",
                offer=sm.get("offer_description") or "",
                name=sm.get("campaign_name") or "",
                location=sm.get("location") or "",
                strategy_json=sm.get("strategy_json"),
            )
            in_win, _ = is_within_prospect_business_hours(sm.get("location", ""), allow_sundays=prof_sm["allow_sundays"])
            if not in_win:
                continue

            from config import settings
            co_name = sm.get("company_name") or "your team"
            sender_sm = prof_sm["sender_name"]
            subject = (sm.get("subject") or "quick follow up").strip()
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"

            cal_url = (getattr(settings, "CALCOM_LINK", "") or "").strip()
            has_real_cal = cal_url.startswith("http") and "your-agency" not in cal_url.lower()
            cal_line = (
                f"If it's easiest to grab a 15-minute slot directly, feel free to pick a time here: {cal_url}\n\n"
                if has_real_cal
                else ""
            )
            if prof_sm["is_restoration"]:
                nudge_body = (
                    f"Hi there,\n\n"
                    f"Just following up briefly on my note below for {co_name} in case things got busy on job sites this week.\n\n"
                    f"{cal_line}"
                    f"Would you like to run a quick test on your own phone this week, or just reply with two times that work?\n\n- {sender_sm}"
                )
            else:
                nudge_body = (
                    f"Hi there,\n\n"
                    f"Just following up briefly on my note below with {co_name} in case your week got busy.\n\n"
                    f"{cal_line}"
                    f"Happy to work around two windows that suit your calendar.\n\n- {sender_sm}"
                )

            res = await safe_mailer.send_plain_email(
                to_email=sm["email"],
                subject=subject,
                body=nudge_body,
                in_reply_to=sm.get("message_id"),
                preferred_account_id=assigned_acc_id,
                allowed_account_ids=prof_sm["allowed_account_ids"],
                account_tag=prof_sm["account_tag"],
                allow_shared_fallback=not bool(prof_sm["strategy"].get("strict_inbox_isolation")),
                is_reply=True,
            )
            if res.get("success"):
                used_acc_id = res.get("account_id") or assigned_acc_id
                msg_id = res.get("message_id")
                c_u = get_connection()
                try:
                    c_u.execute("""
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, action_taken, sent_at)
                    VALUES (?, ?, 'email', ?, ?, 97, 'sent', 0, ?, 'NONE', CURRENT_TIMESTAMP)
                    """, (lead_id, used_acc_id, subject, nudge_body, msg_id))
                    c_u.commit()
                finally:
                    c_u.close()
                reactivated_count += 1
                print(f"[Reactivation] Sent stalled meeting demo closer to {co_name} ({sm['email']}).")
                await safe_mailer.wait_human_delay()

        # Phase 4: Archive non-handoff 'replied' leads once one-shot reactivation (step=98) has gone unanswered >= 7 days
        archived_count = 0
        c_arch = get_connection()
        try:
            cur_arch = c_arch.cursor()
            stale_replied = cur_arch.execute(
                """
                SELECT l.id, l.company_name
                FROM leads l
                JOIN outreach o ON o.lead_id = l.id AND o.sequence_step = 98 AND o.status = 'sent'
                WHERE l.status = 'replied'
                  AND COALESCE(l.human_handoff, 0) = 0
                  AND COALESCE(o.sent_at, o.created_at) <= datetime('now', '-7 days')
                  AND NOT EXISTS (
                      SELECT 1 FROM outreach o2
                      WHERE o2.lead_id = l.id
                        AND o2.id > o.id
                        AND (o2.status = 'replied' OR COALESCE(o2.action_taken, '') IN ('HUMAN_GMAIL_SENT', 'MANUAL_REPLY', 'HUMAN_HANDOFF_INBOUND'))
                  )
                """
            ).fetchall()
            for row in stale_replied:
                cur_arch.execute("UPDATE leads SET status = 'completed_no_reply' WHERE id = ?", (row["id"],))
                archived_count += 1
            if archived_count > 0:
                c_arch.commit()
                print(f"[Reactivation] Archived {archived_count} silent post-reactivation thread(s) to completed_no_reply.")
        finally:
            c_arch.close()

        return {"status": "completed", "reactivated_count": reactivated_count, "archived_count": archived_count}

    async def _evaluate_and_draft_reactivation(
        self,
        company_name: str,
        thread_history: str,
        profile: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        """Uses AI to inspect conversation context and decide whether to send a polite 1-sentence check-in."""
        prof = profile or {"mode": "missed_call_restoration", "is_restoration": True, "sender_name": "Ansh", "offer": ""}
        sender_name = prof.get("sender_name", "Ansh")
        is_restoration = bool(prof.get("is_restoration", True))
        ctx_desc = (
            f"{company_name} (a water damage restoration contractor)"
            if is_restoration
            else f"{company_name} regarding: {prof.get('offer') or 'our outreach thread'}"
        )
        nudge_ask = (
            "Ask simply if they'd still like to see the short 1-minute walkthrough video we recorded for a local restoration shop or test how it runs on their phone."
            if is_restoration
            else "Write a polite, low-pressure 1-sentence follow-up fitting this exact conversation (NEVER mention water damage restoration, homeowners, or missed-call SMS)."
        )
        prompt = f"""
Analyze this email conversation with {ctx_desc}.

Thread History:
{thread_history}

CRITICAL RULES:
1. If the prospect already agreed to a call, confirmed a time, or clicked a link, return "should_reactivate": false, "detected_status": "meeting_booked".
2. If the prospect explicitly asked not to be contacted or said no, return "should_reactivate": false, "detected_status": "unsubscribed".
3. If the prospect asked to be contacted at a future date (e.g. "call me next month", "in 2 weeks"), return "should_reactivate": false, "reason": "deferred".
4. ONLY return "should_reactivate": true if the prospect asked a real question or showed active curiosity, we answered, and then they went completely silent for 48+ hours without scheduling.
5. If eligible, write a warm, 1-2 sentence zero-pressure check-in in plain text (under 35 words) signed "- {sender_name}". Never use unicode em-dashes, "visual capture", "visual workflow", "plain-text walkthrough", or "just bumping this". {nudge_ask}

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
