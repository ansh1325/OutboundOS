import asyncio
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List
from database import get_connection
from core.safe_mailer import safe_mailer
from core.account_pool import account_pool
from core.timezone_helper import is_within_prospect_business_hours

class SequenceManager:
    """
    Manages the Gold-Standard 5-Touch Cadence (15-Day Strategic Spacing):
    - Touch 1 (Day 1): The Conversational Hook
    - Touch 2 (Day 3 / wait 2 days): Specific Leak Detail
    - Touch 3 (Day 7 / wait 4 days): Local Peer Social Proof
    - Touch 4 (Day 11 / wait 4 days): Micro-Asset / Screenshot Offer
    - Touch 5 (Day 15 / wait 4 days): Final Clean Polite Breakup
    - If ANY reply arrives, the sequence is immediately cancelled for that lead!
    """

    CADENCE_INTERVALS = {
        2: 2,  # Wait 2 days after Touch 1
        3: 4,  # Wait 4 days after Touch 2
        4: 4,  # Wait 4 days after Touch 3
        5: 4   # Wait 4 days after Touch 4
    }

    async def process_active_cadence(self) -> Dict[str, Any]:
        """Runs cadence check and sends due follow-ups based on optimal spacing."""
        conn = get_connection()
        cursor = conn.cursor()

        # Only get leads that have been contacted and HAVE NOT replied or unsubscribed
        cursor.execute("""
        SELECT l.id, l.company_name, l.email, l.status, l.location, l.assigned_account_id,
               c.icp_description, c.offer_description, c.name as campaign_name,
               o.id as outreach_id, o.sequence_step, o.subject, o.body, o.sent_at, o.message_id
        FROM leads l
        JOIN campaigns c ON l.campaign_id = c.id
        JOIN outreach o ON l.id = o.lead_id
        WHERE l.status = 'contacted' AND o.status = 'sent' AND c.status = 'active'
        ORDER BY o.sequence_step DESC, o.sent_at DESC
        """)
        active_leads = [dict(r) for r in cursor.fetchall()]

        sent_followups = 0
        held_outside_hours = 0
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

        # Group by lead ID to find the highest completed step
        lead_highest_step = {}
        for row in active_leads:
            lid = row["id"]
            if lid not in lead_highest_step:
                lead_highest_step[lid] = row

        for lead_id, latest in lead_highest_step.items():
            assigned_acc_id = latest.get("assigned_account_id")
            if not safe_mailer.can_send_today(account_id=assigned_acc_id):
                continue
            if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=240):
                continue

            last_step = latest["sequence_step"]
            last_sent_str = latest["sent_at"]

            try:
                last_sent = datetime.fromisoformat(last_sent_str.replace("Z", "+00:00"))
                if last_sent.tzinfo is not None:
                    last_sent = last_sent.astimezone(timezone.utc).replace(tzinfo=None)
            except Exception:
                last_sent = now_utc

            days_passed = (now_utc.date() - last_sent.date()).days
            hours_elapsed = (now_utc - last_sent).total_seconds() / 3600.0

            # If all 5 touches completed, archive lead
            if last_step >= 5:
                print(f"[Cadence] 5-touch sequence completed for {latest['company_name']}. Archiving lead.")
                cursor.execute("UPDATE leads SET status = 'completed_no_reply' WHERE id = ?", (lead_id,))
                cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
                conn.commit()
                continue

            next_step = last_step + 1
            required_wait = self.CADENCE_INTERVALS.get(next_step, 3)

            # Ensure both calendar spacing AND elapsed hours (min wait minus 6h tolerance for jitter)
            if days_passed >= required_wait and hours_elapsed >= (required_wait * 24 - 6):
                cursor.execute("""
                SELECT * FROM outreach 
                WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'
                """, (lead_id, next_step))
                draft_row = cursor.fetchone()
                draft = dict(draft_row) if draft_row else None

                # Just-In-Time Dynamic Generation: Only write the followup the exact day it is due
                if not draft:
                    draft = await self.generate_just_in_time_followup(latest, next_step, cursor, conn)

                if draft:
                    # Prospect Timezone & Industry Peak Window Check
                    ind_hint = f"{latest.get('icp_description') or ''} {latest.get('campaign_name') or ''} {latest.get('company_name') or ''}"
                    in_window, tz_desc = is_within_prospect_business_hours(latest.get("location", ""), industry=ind_hint)
                    if not in_window:
                        held_outside_hours += 1
                        print(f"[Cadence] Holding Touch {next_step} for {latest['company_name']}: {tz_desc}")
                        continue

                    in_reply_to_id = latest.get("message_id")
                    if not in_reply_to_id:
                        cursor.execute("""
                        SELECT message_id FROM outreach
                        WHERE lead_id = ? AND status = 'sent' AND message_id IS NOT NULL
                        ORDER BY sequence_step DESC LIMIT 1
                        """, (lead_id,))
                        prev_mid = cursor.fetchone()
                        in_reply_to_id = prev_mid["message_id"] if prev_mid else None

                    from core.sales_qa_gate import sales_qa_gate
                    qa_subj, qa_body, qa_report = await sales_qa_gate.ensure_send_ready(
                        draft["subject"], draft["body"], step=next_step, company_name=latest["company_name"]
                    )
                    if not qa_report.get("passed"):
                        print(f"[SalesQAGate] 🛑 Blocked Touch {next_step} for {latest['company_name']}: {qa_report.get('issues')}")
                        continue
                    draft["subject"], draft["body"] = qa_subj, qa_body

                    print(f"[Cadence] Sending Touch {next_step} follow-up to {latest['email']} ({latest['company_name']})...")
                    res = await safe_mailer.send_plain_email(
                        to_email=latest["email"],
                        subject=draft["subject"],
                        body=draft["body"],
                        in_reply_to=in_reply_to_id,
                        preferred_account_id=assigned_acc_id
                    )
                    if res.get("success"):
                        used_acc_id = res.get("account_id") or assigned_acc_id
                        msg_id = res.get("message_id")
                        cursor.execute("""
                        UPDATE outreach
                        SET status = 'sent', account_id = ?, message_id = COALESCE(?, message_id), sent_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """, (used_acc_id, msg_id, draft["id"]))
                        if used_acc_id and used_acc_id != assigned_acc_id:
                            cursor.execute("UPDATE leads SET assigned_account_id = ? WHERE id = ?", (used_acc_id, lead_id))
                        conn.commit()
                        sent_followups += 1
                        await safe_mailer.wait_human_delay()
                    elif res.get("limit_exceeded"):
                        print(f"[Cadence] ⏳ Account {assigned_acc_id} reached Google rolling daily limit. Preserving Touch {next_step} for next cycle.")
                        continue
                    elif res.get("bounced"):
                        err_text = res.get("error", "SMTP 550 bounce")
                        cursor.execute("UPDATE outreach SET status = 'bounced', error_message = ? WHERE id = ?", (err_text, draft["id"]))
                        cursor.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead_id,))
                        cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
                        conn.commit()
                        print(f"[Cadence] 🛑 Lead {latest['company_name']} ({latest['email']}) hard bounced. Sequence cancelled & suppressed.")
                    elif not res.get("held"):
                        err_text = res.get("error", "SMTP send failure")
                        err_low = err_text.lower()
                        is_transient = any(tok in err_low for tok in ("11001", "getaddrinfo", "timed out", "timeout", "connection refused", "network unreachable"))
                        if is_transient:
                            cursor.execute("UPDATE outreach SET error_message = ? WHERE id = ?", (err_text, draft["id"]))
                        else:
                            cursor.execute("""
                            UPDATE outreach SET status = 'failed', error_message = ? WHERE id = ?
                            """, (err_text, draft["id"]))
                        conn.commit()

        conn.close()
        return {"followups_sent": sent_followups, "held_outside_hours": held_outside_hours}

    async def run_daily_outreach_cycle(self) -> Dict[str, Any]:
        """
        Master Daily Sending Controller:
        1. Priority 1: Dispatches due follow-up emails (Touch 2, 3, 4, 5).
        2. Priority 2: Fills remaining daily quota (up to 30/day per account) with fresh Touch 1 emails.
        3. Priority 3: Polls inboxes via IMAP for prospect replies and halts replied sequences.
        Guarantees strict 30 emails/day cap per account across your inbox pool.
        """
        # Step 1: Send due follow-ups first
        followup_results = await self.process_active_cadence()
        followups_sent = followup_results.get("followups_sent", 0)
        held_outside_hours = followup_results.get("held_outside_hours", 0)

        # Step 2: Fill remaining quota with fresh Touch 1 leads
        new_leads_sent = 0
        conn = get_connection()
        cursor = conn.cursor()

        cursor.execute("""
        SELECT l.id, l.company_name, l.email, l.location, l.campaign_id,
               c.icp_description, c.name as campaign_name,
               o.id as outreach_id, o.subject, o.body
        FROM leads l
        JOIN campaigns c ON l.campaign_id = c.id
        JOIN outreach o ON l.id = o.lead_id
        WHERE l.status IN ('ready_for_outreach', 'audited', 'discovered')
          AND o.sequence_step = 1 AND o.status = 'drafted'
          AND l.email != '' AND l.email IS NOT NULL
          AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
          AND c.status = 'active'
        ORDER BY l.lead_score DESC, l.id ASC
        """)
        pending_new_leads = [dict(r) for r in cursor.fetchall()]

        for lead in pending_new_leads:
            # Check if accounts in pool still have capacity today (< 30/day limit)
            if not safe_mailer.can_send_today():
                print(f"[DailyCycle] Daily sending capacity reached across active inboxes. Pausing.")
                break

            # Timezone and industry peak window check
            ind_hint = f"{lead.get('icp_description') or ''} {lead.get('campaign_name') or ''} {lead.get('company_name') or ''}"
            in_window, tz_desc = is_within_prospect_business_hours(lead.get("location", ""), industry=ind_hint)
            if not in_window:
                held_outside_hours += 1
                continue

            # Ensure an account is available and cooled down (4-minute per-account pacing with round-robin interleaving)
            account = account_pool.get_next_available_account(min_cooldown_seconds=240)
            if not account:
                wait_sec = account_pool.get_min_wait_for_available_account(min_cooldown_seconds=240)
                if wait_sec is None:
                    print("[DailyCycle] All active inboxes have hit today's limit. Stopping fresh sends until next cycle.")
                    break
                sleep_sec = min(max(wait_sec + 1.5, 5.0), 300.0)
                print(f"[DailyCycle] Waiting {int(sleep_sec)}s for next account cooldown before dispatching {lead['company_name']}...")
                await asyncio.sleep(sleep_sec)
                account = account_pool.get_next_available_account(min_cooldown_seconds=240)
                if not account:
                    continue

            from core.sales_qa_gate import sales_qa_gate
            qa_subj, qa_body, qa_report = await sales_qa_gate.ensure_send_ready(
                lead["subject"], lead["body"], step=1, company_name=lead["company_name"]
            )
            if not qa_report.get("passed"):
                print(f"[SalesQAGate] 🛑 Blocked Touch 1 for {lead['company_name']}: {qa_report.get('issues')}")
                continue
            lead["subject"], lead["body"] = qa_subj, qa_body

            print(f"[DailyCycle] Dispatching Day 1 email to {lead['company_name']} via {account['email']}...")
            res = await safe_mailer.send_plain_email(
                to_email=lead["email"],
                subject=lead["subject"],
                body=lead["body"],
                preferred_account_id=account["id"]
            )
            if res.get("success"):
                acc_id = res.get("account_id")
                msg_id = res.get("message_id")
                cursor.execute("""
                UPDATE outreach
                SET status = 'sent', account_id = ?, message_id = COALESCE(?, message_id), sent_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (acc_id, msg_id, lead["outreach_id"]))
                cursor.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?",
                               (acc_id, lead["id"]))
                conn.commit()
                new_leads_sent += 1
                await safe_mailer.wait_human_delay()
            elif res.get("limit_exceeded"):
                print(f"[DailyCycle] ⏳ Account {account['email']} reached Google rolling daily limit. Preserving {lead['company_name']} for next cycle.")
                continue
            elif res.get("bounced"):
                err_text = res.get("error", "SMTP 550 bounce")
                cursor.execute("UPDATE outreach SET status = 'bounced', error_message = ? WHERE id = ?", (err_text, lead["outreach_id"]))
                cursor.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead["id"],))
                cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],))
                conn.commit()
                print(f"[DailyCycle] 🛑 Lead {lead['company_name']} ({lead['email']}) hard bounced. Added to suppression list.")
            elif not res.get("held"):
                err_text = res.get("error", "SMTP send failure")
                err_low = err_text.lower()
                is_transient = any(tok in err_low for tok in ("11001", "getaddrinfo", "timed out", "timeout", "connection refused", "network unreachable"))
                if is_transient:
                    cursor.execute("UPDATE outreach SET error_message = ? WHERE id = ?", (err_text, lead["outreach_id"]))
                else:
                    cursor.execute("UPDATE outreach SET status = 'failed', error_message = ? WHERE id = ?",
                                   (err_text, lead["outreach_id"]))
                conn.commit()

        conn.close()

        # Step 3: Run inbox reply poll
        from core.imap_poller import imap_poller
        poll_res = await imap_poller.poll_all_accounts()

        summary = account_pool.get_pool_summary()

        return {
            "followups_sent": followups_sent,
            "new_leads_contacted": new_leads_sent,
            "held_outside_hours": held_outside_hours,
            "total_sent_today": summary.get("total_sent_today", followups_sent + new_leads_sent),
            "remaining_daily_capacity": summary.get("remaining_capacity", 0),
            "replies_detected": poll_res.get("new_replies_found", 0),
            "accounts_in_pool": summary.get("total_accounts", 0)
        }

    async def generate_just_in_time_followup(self, lead: Dict[str, Any], step: int, cursor, conn) -> Optional[Dict[str, Any]]:
        """
        Just-in-Time Dynamic Followup Generator:
        - Generates Touch 2, 3, 4, 5 the exact day it is due using live SecondBrainOS learnings.
        - Never stuffs calls/meetings into prospects before they reply—purely gives helpful reasons to reply.
        - Zero wasted drafts for leads who already replied.
        """
        company = lead.get("company_name", "your team")
        city = (lead.get("location") or "your area").split(",")[0].strip()
        orig_subject = lead.get("subject") or f"after-hours water dispatch in {city}"
        orig_body = (lead.get("body") or "")[:320]
        subject = f"Re: {orig_subject}" if not orig_subject.lower().startswith("re:") else orig_subject

        from config import settings
        from core.feedback_loop import second_brain
        from core.llm_client import llm
        from core.clean_copywriter import sanitize_body
        heuristics = second_brain.get_second_brain_heuristics()

        step_goals = {
            2: "Touch 2 (Day 3): Add one sharp, helpful operational insight on callers hanging up in 60s when lines ring out—give them an easy reason to reply over email without asking for a call.",
            3: "Touch 3 (Day 7): Share a grounded observation on how independent restoration crews capture job-site overflow by SMS—stay curious and conversational.",
            4: "Touch 4 (Day 11): Offer a helpful 2-sentence plain-text explanation of how this sits quietly behind their existing number—NO call pushing or video promises.",
            5: "Touch 5 (Day 15): Warm, brief breakup releasing any pressure while leaving the door open."
        }
        goal = step_goals.get(step, step_goals[5])

        body = ""
        try:
            prompt = f"""
Write a brief, natural plain-text follow-up email (20 to 42 words max) in the same thread to {company} in {city}.

WHAT WE PREVIOUSLY SENT ON TOUCH 1:
{orig_body or "(Initial note about missed emergency calls and 15-sec photo text-back)"}

STEP GOAL:
{goal}

{f"SECOND BRAIN ADAPTIVE MEMORY (APPLY WINNERS, AVOID PRUNED):\n{heuristics}" if heuristics else ""}

STRICT RULES:
- Prospect has NOT replied yet: DO NOT push for a call, meeting, calendar link, or video!
- Be genuinely helpful and give them an easy reason to reply in text.
- Zero fluff like "just bumping this" or "did you see my last email".
- Do NOT include any sign-off or personal name (no 'Warm regards', 'Best, Ansh', or '- Ansh'). End directly on the question or closing thought.
- Return ONLY JSON with key "body".
"""
            llm_res = await llm.generate_json(prompt, "You write concise, non-pushy B2B follow-up emails grounded in operational value.")
            raw_body = (llm_res.get("body") or "").strip() if isinstance(llm_res, dict) else ""
            b_low = raw_body.lower()
            has_fake_obs = any(tok in b_low for tok in ("riverside", "maple st", "you posted", "posted last week"))
            if raw_body and len(raw_body.split()) >= 10 and "calendly" not in b_low and "video" not in b_low and not has_fake_obs:
                body = sanitize_body(raw_body, max_words=55)
        except Exception:
            body = ""

        if not body:
            icp_txt = (lead.get("icp_description") or "").lower()
            offer_txt = (lead.get("offer_description") or "").strip()
            is_water_fu = (not icp_txt) or any(k in icp_txt for k in ("water", "restoration", "flood", "mitigation"))
            if not is_water_fu and offer_txt:
                if step in (2, 3):
                    body = f"Hey {company} team,\n\nQuick follow-up—curious how you're currently handling {offer_txt.lower()} in {city} without adding manual work?"
                elif step == 4:
                    body = f"Hey {company} team,\n\nHappy to share in two lines over email how {offer_txt.lower()} plugs right into your existing workflow. Worth a quick look?"
                else:
                    body = f"Closing the loop on this for {company}. If {offer_txt.lower()} ever becomes a priority, just reply here anytime."
            elif step == 2:
                body = (
                    f"Hey {company} team,\n\n"
                    f"Quick note—most emergency callers dial the next company within 60 seconds if a line rings out. An automatic 15-second text keeps them locked in before they bounce.\n\n"
                    f"How are after-hours calls handled today?"
                )
            elif step == 3:
                body = (
                    f"Hey {company} team,\n\n"
                    f"Most independent crews in {city} use instant missed-call texting so techs on a wet dry-out don't lose new jobs.\n\n"
                    f"Does overflow ever slip through on busy nights?"
                )
            elif step == 4:
                body = (
                    f"Hey {company} team,\n\n"
                    f"Happy to share in two lines over email how this plugs behind your existing dispatch number with zero new apps for your crew.\n\n"
                    f"Curious to see how it works, or already covered?"
                )
            else:
                body = (
                    f"Closing the loop on this for {company}.\n\n"
                    f"If catching after-hours water calls ever moves up the priority list, just reply here anytime. Wishing you and the crew a busy season!"
                )

        cursor.execute("""
        INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status)
        VALUES (?, 'email', ?, ?, ?, 'drafted')
        """, (lead["id"], subject, body, step))
        conn.commit()
        
        draft_id = cursor.lastrowid
        cursor.execute("SELECT * FROM outreach WHERE id = ?", (draft_id,))
        row = cursor.fetchone()
        if not row:
            return None
        if hasattr(row, "keys"):
            return dict(row)
        cols = [c[0] for c in cursor.description]
        return dict(zip(cols, row))

sequence_manager = SequenceManager()
