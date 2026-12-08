import asyncio
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional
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

    _BAD_SUBJ_TOKENS = (
        "main st", "riverside", "maple st", "aurora award", "water regs",
        "turnaround", "congrats on", "noticed your recent", "flood cleanup post",
        "leak response",
    )

    @staticmethod
    def _compute_adaptive_cooldown_seconds(remaining_capacity: int, active_accounts: int) -> int:
        """
        Computes per-account cooldown so remaining daily quota finishes before US close,
        even after mid-day shutdowns or when scaling across N accounts.
        """
        if remaining_capacity <= 0 or active_accounts <= 0:
            return 180
        from zoneinfo import ZoneInfo
        now_pt = datetime.now(ZoneInfo("America/Los_Angeles"))
        close_pt = now_pt.replace(hour=20, minute=30, second=0, microsecond=0)
        secs_left = max(300.0, (close_pt - now_pt).total_seconds())
        per_acc_remaining = max(1, (remaining_capacity + active_accounts - 1) // active_accounts)
        if secs_left <= 4.5 * 3600.0:
            return max(45, min(180, int((secs_left * 0.65) / per_acc_remaining)))
        return 180

    async def process_active_cadence(self, cooldown_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Runs cadence check and sends due follow-ups based on optimal spacing."""
        conn = get_connection()
        cursor = conn.cursor()

        # Only get leads that have been contacted and HAVE NOT replied or unsubscribed
        cursor.execute("""
        SELECT l.id, l.company_name, l.email, l.status, l.location, l.assigned_account_id,
               l.decision_maker, COALESCE(l.site_signal, '') as site_signal, COALESCE(l.lead_score, 0) as lead_score,
               c.icp_description, c.offer_description, c.name as campaign_name,
               o.id as outreach_id, o.sequence_step, o.subject, o.body, o.sent_at, o.message_id
        FROM leads l
        JOIN campaigns c ON l.campaign_id = c.id
        JOIN outreach o ON l.id = o.lead_id
        WHERE l.status = 'contacted' AND o.status = 'sent' AND c.status = 'active'
        ORDER BY COALESCE(l.lead_score, 0) DESC, o.sequence_step DESC, o.sent_at DESC
        """)
        active_leads = [dict(r) for r in cursor.fetchall()]

        sent_followups = 0
        held_outside_hours = 0
        held_cooldown = 0
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        pool_pre = account_pool.get_pool_summary()
        active_cnt = max(1, int(pool_pre.get("total_accounts", 1) or 1))
        rem_cap_pre = int(pool_pre.get("remaining_capacity", 0) or 0)
        eff_cooldown = cooldown_seconds if cooldown_seconds is not None else self._compute_adaptive_cooldown_seconds(rem_cap_pre, active_cnt)
        is_catchup = eff_cooldown < 180

        # Group by lead ID to find the highest completed step
        lead_highest_step = {}
        for row in active_leads:
            lid = row["id"]
            if lid not in lead_highest_step:
                lead_highest_step[lid] = row

        # Interleave leads round-robin across assigned_account_id so one cooled-down inbox never blocks others
        by_acc = {}
        for lead_id, latest in lead_highest_step.items():
            by_acc.setdefault(latest.get("assigned_account_id") or 0, []).append((lead_id, latest))
        interleaved_leads = []
        acc_queues = list(by_acc.values())
        idx_rr = 0
        while True:
            added_any = False
            for q in acc_queues:
                if idx_rr < len(q):
                    interleaved_leads.append(q[idx_rr])
                    added_any = True
            if not added_any:
                break
            idx_rr += 1

        for lead_id, latest in interleaved_leads:
            assigned_acc_id = latest.get("assigned_account_id")
            if not safe_mailer.can_send_today(account_id=assigned_acc_id):
                continue
            if assigned_acc_id and account_pool.is_account_in_cooldown(assigned_acc_id, min_cooldown_seconds=eff_cooldown):
                held_cooldown += 1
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
                # Prospect Timezone & Industry Peak Window Check FIRST (saves 100k+ daily LLM tokens when held)
                ind_hint = f"{latest.get('icp_description') or ''} {latest.get('campaign_name') or ''} {latest.get('company_name') or ''}"
                in_window, tz_desc = is_within_prospect_business_hours(latest.get("location", ""), industry=ind_hint)
                if not in_window:
                    held_outside_hours += 1
                    print(f"[Cadence] Holding Touch {next_step} for {latest['company_name']}: {tz_desc}")
                    continue

                cursor.execute("""
                SELECT * FROM outreach 
                WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'
                """, (lead_id, next_step))
                draft_row = cursor.fetchone()
                draft = dict(draft_row) if draft_row else None

                # Just-In-Time Dynamic Generation: Only write the followup when ready to dispatch
                if not draft:
                    draft = await self.generate_just_in_time_followup(latest, next_step, cursor, conn)

                if draft:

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
                    if any(tok in (draft.get("subject") or "").lower() for tok in self._BAD_SUBJ_TOKENS):
                        city_clean = (latest.get("location") or "your area").split(",")[0].strip().lower()
                        draft["subject"] = f"Re: missed water calls in {city_clean}"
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
                        await safe_mailer.wait_human_delay(active_accounts=active_cnt, catchup_mode=is_catchup)
                    elif res.get("limit_exceeded"):
                        print(f"[Cadence] ⏳ Account {assigned_acc_id} reached Google rolling daily limit. Preserving Touch {next_step} for next cycle.")
                        continue
                    elif res.get("bounced"):
                        err_text = res.get("error", "SMTP 550 bounce")
                        b_acc_id = res.get("account_id") or assigned_acc_id
                        cursor.execute("UPDATE outreach SET status = 'bounced', account_id = COALESCE(account_id, ?), sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP), error_message = ? WHERE id = ?", (b_acc_id, err_text, draft["id"]))
                        cursor.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead_id,))
                        cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
                        conn.commit()
                        print(f"[Cadence] 🛑 Lead {latest['company_name']} ({latest['email']}) hard bounced. Sequence cancelled & suppressed.")
                    elif not res.get("held"):
                        err_text = res.get("error", "SMTP send failure")
                        f_acc_id = res.get("account_id") or assigned_acc_id
                        err_low = err_text.lower()
                        is_transient = any(tok in err_low for tok in ("11001", "getaddrinfo", "timed out", "timeout", "connection refused", "network unreachable"))
                        if is_transient:
                            cursor.execute("UPDATE outreach SET error_message = ? WHERE id = ?", (err_text, draft["id"]))
                        else:
                            cursor.execute("""
                            UPDATE outreach SET status = 'failed', account_id = COALESCE(account_id, ?), sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP), error_message = ? WHERE id = ?
                            """, (f_acc_id, err_text, draft["id"]))
                        conn.commit()

        conn.close()
        return {"followups_sent": sent_followups, "held_outside_hours": held_outside_hours, "held_cooldown": held_cooldown}

    async def run_daily_outreach_cycle(self) -> Dict[str, Any]:
        """
        Master Daily Sending Controller:
        1. Priority 1: Dispatches due follow-up emails (Touch 2, 3, 4, 5).
        2. Priority 2: Fills remaining daily quota across ALL N active accounts with fresh Touch 1 emails.
        3. Priority 3: Polls inboxes via IMAP for prospect replies and halts replied sequences.
        """
        pool_now = account_pool.get_pool_summary()
        active_cnt = max(1, int(pool_now.get("total_accounts", 1) or 1))
        rem_cap_now = int(pool_now.get("remaining_capacity", 0) or 0)
        eff_cooldown = self._compute_adaptive_cooldown_seconds(rem_cap_now, active_cnt)
        is_catchup = eff_cooldown < 180

        # Step 1: Send due follow-ups first
        followup_results = await self.process_active_cadence(cooldown_seconds=eff_cooldown)
        followups_sent = followup_results.get("followups_sent", 0)
        held_outside_hours = followup_results.get("held_outside_hours", 0)
        held_cooldown = followup_results.get("held_cooldown", 0)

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

            # Ensure an account is available and cooled down (adaptive per-account pacing across all N inboxes)
            account = account_pool.get_next_available_account(min_cooldown_seconds=eff_cooldown)
            if not account:
                wait_sec = account_pool.get_min_wait_for_available_account(min_cooldown_seconds=eff_cooldown)
                if wait_sec is None:
                    print("[DailyCycle] All active inboxes have hit today's limit. Stopping fresh sends until next cycle.")
                    break
                sleep_sec = min(max(wait_sec + 1.5, 5.0), 300.0)
                print(f"[DailyCycle] Waiting {int(sleep_sec)}s for next account cooldown before dispatching {lead['company_name']}...")
                await asyncio.sleep(sleep_sec)
                account = account_pool.get_next_available_account(min_cooldown_seconds=eff_cooldown)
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
                await safe_mailer.wait_human_delay(active_accounts=active_cnt, catchup_mode=is_catchup)
            elif res.get("limit_exceeded"):
                print(f"[DailyCycle] ⏳ Account {account['email']} reached Google rolling daily limit. Preserving {lead['company_name']} for next cycle.")
                continue
            elif res.get("bounced"):
                err_text = res.get("error", "SMTP 550 bounce")
                b_acc_id = res.get("account_id") or account["id"]
                cursor.execute("UPDATE outreach SET status = 'bounced', account_id = COALESCE(account_id, ?), sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP), error_message = ? WHERE id = ?", (b_acc_id, err_text, lead["outreach_id"]))
                cursor.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead["id"],))
                cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],))
                conn.commit()
                print(f"[DailyCycle] 🛑 Lead {lead['company_name']} ({lead['email']}) hard bounced. Added to suppression list.")
            elif not res.get("held"):
                err_text = res.get("error", "SMTP send failure")
                f_acc_id = res.get("account_id") or account["id"]
                err_low = err_text.lower()
                is_transient = any(tok in err_low for tok in ("11001", "getaddrinfo", "timed out", "timeout", "connection refused", "network unreachable"))
                if is_transient:
                    cursor.execute("UPDATE outreach SET error_message = ? WHERE id = ?", (err_text, lead["outreach_id"]))
                else:
                    cursor.execute("UPDATE outreach SET status = 'failed', account_id = COALESCE(account_id, ?), sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP), error_message = ? WHERE id = ?",
                                   (f_acc_id, err_text, lead["outreach_id"]))
                conn.commit()

        conn.close()

        # Step 3: Run inbox reply poll (skip if background 2.5m listener just polled)
        from core.imap_poller import imap_poller
        poll_res = await imap_poller.poll_all_accounts(skip_if_recent_seconds=60.0)

        summary = account_pool.get_pool_summary()

        return {
            "followups_sent": followups_sent,
            "new_leads_contacted": new_leads_sent,
            "held_outside_hours": held_outside_hours,
            "held_cooldown": held_cooldown,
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
        raw_orig_subj = (lead.get("subject") or "").strip()
        if not raw_orig_subj or any(tok in raw_orig_subj.lower() for tok in self._BAD_SUBJ_TOKENS):
            orig_subject = f"missed water calls in {city.lower()}"
        else:
            orig_subject = raw_orig_subj
        orig_body = (lead.get("body") or "")[:360]
        subject = f"Re: {orig_subject}" if not orig_subject.lower().startswith("re:") else orig_subject

        from config import settings
        from core.feedback_loop import second_brain
        from core.llm_client import llm
        from core.clean_copywriter import sanitize_body, _safe_company_greeting, _safe_first_name, JARGON_PHRASES
        heuristics = second_brain.get_second_brain_heuristics()
        first_name = _safe_first_name(lead.get("decision_maker"))
        greeting = _safe_company_greeting(company, first_name)
        has_real_co = _safe_company_greeting(company, "") != "Hi there,"
        safe_company = company if has_real_co else "your team"
        site_signal = (lead.get("site_signal") or "").strip()

        step_goals = {
            2: f"Touch 2 (Day 3): Clear 45-85 word business follow-up (up to 100 words max) without repeating Touch 1—show why missed-call text follow-up turns voicemail hang-ups into ready-to-book address + damage photo leads directly to dispatch, and explicitly offer to send a quick demo tailored specifically for {safe_company} with ONE question: 'Want me to send over a custom demo built specifically for {safe_company}?'",
            3: f"Touch 3 (Day 7): Practical 45-85 word follow-up removing friction—done-for-you around their existing office line & answering setup, zero number changes, nothing extra for field crews, and backed by a full 30-day money-back guarantee. Ask ONE question offering a custom demo tailored specifically for {safe_company}.",
            4: f"Touch 4 (Day 11): Crisp 40-80 word offer to record and send a short demo video specifically tailored with {safe_company}'s branding + full 30-day money-back guarantee so they can judge the caller flow effortlessly—no pressure.",
            5: "Touch 5 (Day 15): Brief 25-45 word polite closing note releasing any pressure."
        }
        goal = step_goals.get(step, step_goals[5])

        body = ""
        try:
            prompt = f"""
Write a clear, natural, human follow-up email (45 to 90 words, strictly 100 words max) in the same thread to {safe_company} in {city}.

START WITH GREETING: "{greeting}"

WHAT WE PREVIOUSLY SENT ON TOUCH 1:
{orig_body or "(Initial note about catching missed emergency calls from their existing phone number)"}
{f"\nVERIFIED WEBSITE DETAIL: {site_signal}\n" if site_signal else ""}
STEP GOAL:
{goal}

{f"SECOND BRAIN ADAPTIVE MEMORY (APPLY WINNERS, AVOID PRUNED):\n{heuristics}" if heuristics else ""}

ANTI-SLOP & ZERO-LIE RULES:
- Sound like an experienced commercial partner texting/emailing a shop owner — NEVER call yourself a developer or software builder, and NEVER lecture them on forwarding wiring or backend mechanics unasked!
- STRICT ZERO-LIE RULE: NEVER invent recent local storms, recent floods, river road cleanups, or social media posts!
- FORBIDDEN CLICHES: NEVER write "Just a quick thought from my end", "when a line goes unanswered", "dial the next shop on Google", "automatic check-in text", "smooth process", "tied up on a job", "walking out the door", "no strings attached", "i'd love to", "pain right now", "$4,000-$8,000", "how our line works", or any jargon ("intake log", "dispatch ticket", "capture flow", "photo text-back").
- Keep to ONE single clear question at the end (never stack 2 separate questions).
- Prospect has NOT replied yet: DO NOT push calls, meetings, or calendar links.
- FORBIDDEN CLONES: NEVER write "slips through the cracks", "while a crew is already on site", "How do you capture a homeowner's address", or "dial the next".
- Stay at or under 100 words MAX (use natural 45-90 words when clarity helps reply rate).
- NEVER sign with any personal name ("Ansh", "Aaron", "Best,").
- Return ONLY JSON with key "body".
"""
            from core.sales_qa_gate import FAKE_EVENT_REGEX
            llm_res = await llm.generate_json(prompt, "You write clear, natural B2B follow-ups (up to 100 words max) that sound completely human with zero invented emergencies.")
            raw_body = (llm_res.get("body") or "").strip() if isinstance(llm_res, dict) else ""
            b_low = raw_body.lower()
            has_bad = raw_body.count("?") > 1 or any(tok in b_low for tok in (
                "riverside st", "maple st", "main st", "aurora award", "water regs", "you posted",
                "posted last week", "walking out the door", "no strings attached", "pain right now",
                "$4,000-$8,000", "$4,000‑$8,000", "thought from my end", "before dialing the next",
                "dial the next shop", "tied up on a job", "smooth process", "aaron",
                "recent flood", "flood response", "river road", "storm that flooded", "how our line works",
                "slips through the cracks", "slip through the cracks", "while a crew is already on site",
                "software builder", "i am a developer", "i'm a developer", "early test spots", "small tool",
            ))
            has_fake_event = bool(FAKE_EVENT_REGEX.search(raw_body))
            has_jargon = any(j in b_low for j in JARGON_PHRASES)
            if raw_body and len(raw_body.split()) >= 15 and "calendly" not in b_low and not has_bad and not has_fake_event and not has_jargon:
                body = sanitize_body(raw_body, max_words=100)
        except Exception:
            body = ""

        if not body:
            icp_txt = (lead.get("icp_description") or "").lower()
            offer_txt = (lead.get("offer_description") or "").strip()
            is_water_fu = (not icp_txt) or any(k in icp_txt for k in ("water", "restoration", "flood", "mitigation"))
            if not is_water_fu and offer_txt:
                if step in (2, 3):
                    body = f"{greeting}\n\nQuick check-in — do busy-hour or late calls at {safe_company} ever roll to voicemail, or does staff answer every ring live?"
                elif step == 4:
                    body = f"{greeting}\n\nWant me to reply in 2 lines showing how teams catch missed calls off their current number, or are you all set?"
                else:
                    body = f"Closing the loop for {safe_company} — if missed call coverage ever comes up later this year, feel free to reply here."
            elif step == 2:
                body = sanitize_body(
                    f"{greeting}\n\n"
                    f"{{Quick follow-up|Checking back briefly}} — most emergency callers {{hang up|move on}} instead of waiting on hold or leaving a voicemail. Our missed-call text service {{responds automatically|replies within seconds}} so they send their property address and a damage photo before {{calling elsewhere|reaching another crew}}.\n\n"
                    f"{{Want me to send a quick custom demo tailored specifically for|Open to me recording a brief demo video built specifically for}} {safe_company}?",
                    max_words=100,
                )
            elif step == 3:
                body = sanitize_body(
                    f"{greeting}\n\n"
                    f"{{Everything runs done-for-you|Our team handles setup completely}} around your existing office line and answering setup—your customers {{call the exact same number|keep dialing your main line}}, your crew {{learns zero new tools|keeps their normal routine}}, and we back every launch with a 30-day money-back guarantee.\n\n"
                    f"{{Want to see a custom demo tailored for|Helpful on busy nights for}} {safe_company}, or already airtight?",
                    max_words=100,
                )
            elif step == 4:
                body = sanitize_body(
                    f"{greeting}\n\n"
                    f"{{Happy to send over a short demo video tailored specifically for|Can record a quick custom walkthrough made specifically for}} {safe_company} so you can see the {{exact homeowner experience|caller text and photo alert flow}} yourself—plus everything starts month-to-month with a 30-day money-back guarantee.\n\n"
                    f"{{Want me to send that custom demo over|Fair to drop that custom demo here}}?",
                    max_words=100,
                )
            else:
                body = sanitize_body(
                    f"{{Haven't heard back so I'll leave it here|Closing the loop for now}} for {safe_company}. {{If capturing missed after-hours calls ever becomes a priority|If overflow call recovery moves up your list}}, {{reply anytime|feel free to reach back out}}.",
                    max_words=100,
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
