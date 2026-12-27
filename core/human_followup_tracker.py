import html as _html
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from database import get_connection


# Progressive human deal-closing cadence (same-day 2h urgency when MEETING_READY, then +2d, +3d, +4d, +5d, +6d):
HUMAN_FOLLOWUP_INTERVALS_HOURS: Dict[int, float] = {
    1: 48.0,
    2: 72.0,
    3: 96.0,
    4: 120.0,
    5: 144.0,
}
SAME_DAY_BOOKING_NUDGE_HOURS = 2.0
MAX_HUMAN_FOLLOWUPS = 5


def _parse_utc(ts_str: Optional[str]) -> Optional[datetime]:
    if not ts_str:
        return None
    try:
        dt = datetime.fromisoformat(str(ts_str).strip().replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _build_suggested_followup(company_name: str, step_num: int, prospect_name_hint: str = "", mode: str = "missed_call_restoration") -> str:
    target = prospect_name_hint.strip() or "there"
    co = company_name or "your team"
    if mode == "job_search":
        templates = {
            1: f"Hey {target}, just following up briefly in case my last note got buried - still excited about what {co} is building.",
            2: f"Hi {target}, happy to share a quick walkthrough of my recent projects whenever you have a spare few minutes this week.",
            3: f"Hey {target}, checking in one more time on whether the team at {co} has capacity for an intern or contributor right now.",
            4: f"Hi {target}, should I keep {co} on my radar for upcoming engineering roles this quarter, or is hiring paused for now?",
            5: f"Hey {target}, won't keep crowding your inbox - appreciate your time and feel free to reply anytime if a spot opens up at {co}.",
        }
        return templates.get(step_num, templates[5])
    if mode != "missed_call_restoration":
        templates = {
            1: f"Hey {target}, just checking in to see if you had a chance to look over my previous note for {co}.",
            2: f"Hi {target}, keeping this quick - happy to send over a brief concrete example tailored to {co} if useful.",
            3: f"Hey {target}, open to a short 10-minute chat this week if exploring this makes sense for {co}.",
            4: f"Hi {target}, should I keep this on the radar for {co}, or is it not a priority right now?",
            5: f"Hey {target}, won't keep crowding your inbox - feel free to reply anytime if things shift at {co}.",
        }
        return templates.get(step_num, templates[5])
    templates = {
        1: f"Hey {target}, just checking in to see if you had a chance to look over that walkthrough for {co}. Curious what you thought.",
        2: f"Hi {target}, keeping this quick - any thoughts on how that missed-call text workflow would fit with what {co} already runs?",
        3: f"Hey {target}, happy to help put this live on your phone whenever you have a spare 10 minutes this week if you want to test it.",
        4: f"Hi {target}, should I keep this on the radar for {co}, or are you all covered on after-hours calls for now?",
        5: f"Hey {target}, won't keep crowding your inbox - if missed after-hours calls ever come up again for {co}, feel free to reply anytime.",
    }
    return templates.get(step_num, templates[5])


class HumanFollowupTracker:
    """
    Tracks active 1-on-1 human-handoff conversations (`human_handoff = 1`):
    - Reminds the user via Telegram up to 5 times at spaced multi-day intervals (+2d, +3d, +4d, +5d, +6d).
    - Automatically respects manual emails sent directly from Gmail (via IMAPPoller Sent Mail sync).
    - Stops all follow-up reminders permanently after 5 touches; inbound replies still alert immediately.
    """

    async def check_and_notify_due_followups(self, respect_quiet_hours: bool = True) -> Dict[str, Any]:
        # Avoid waking the user between midnight and 8:00 AM local desktop time
        if respect_quiet_hours and datetime.now().hour < 8:
            return {"notified": 0, "skipped_quiet_hours": True}

        from core.notifier import notifier

        conn = get_connection()
        due_items: List[Dict[str, Any]] = []
        try:
            cur = conn.cursor()
            rows = cur.execute(
                """
                SELECT l.id, l.company_name, l.email, l.location, l.status,
                       l.assigned_account_id, l.campaign_id, l.decision_maker, l.created_at,
                       c.name AS campaign_name, c.offer_description, c.icp_description, c.strategy_json,
                       COALESCE(l.human_followup_count, 0) AS human_followup_count,
                       l.human_last_outbound_at, l.human_last_nudge_at,
                       ea.email AS inbox_email,
                       (
                           SELECT o_m.action_taken FROM outreach o_m
                           WHERE o_m.lead_id = l.id AND o_m.sequence_step = 99
                           ORDER BY o_m.id DESC LIMIT 1
                       ) AS latest_inbound_action,
                       (
                           SELECT o.subject FROM outreach o
                           WHERE o.lead_id = l.id AND o.status IN ('sent', 'replied') AND COALESCE(o.is_warmup, 0) = 0
                             AND o.subject IS NOT NULL AND o.subject != ''
                           ORDER BY o.id DESC LIMIT 1
                       ) AS latest_subject,
                       (
                           SELECT COALESCE(o.sent_at, o.created_at) FROM outreach o
                           WHERE o.lead_id = l.id AND o.status IN ('sent', 'replied') AND COALESCE(o.is_warmup, 0) = 0
                           ORDER BY COALESCE(o.sent_at, o.created_at) DESC, o.id DESC LIMIT 1
                       ) AS latest_touch_at,
                       (
                           SELECT o.reply_snippet FROM outreach o
                           WHERE o.lead_id = l.id AND o.status = 'replied' AND o.reply_snippet IS NOT NULL AND o.reply_snippet != ''
                           ORDER BY o.id DESC LIMIT 1
                       ) AS latest_reply,
                       (
                           SELECT pm.sender_email FROM processed_inbox_messages pm
                           WHERE pm.sender_email IS NOT NULL AND pm.sender_email != ''
                             AND COALESCE(pm.detected_intent, '') NOT IN ('HUMAN_GMAIL_SENT', 'WARMUP_PEER', 'BOUNCE')
                             AND LOWER(TRIM(pm.sender_email)) != LOWER(TRIM(COALESCE(ea.email, '')))
                             AND (
                                 LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(l.email))
                                 OR EXISTS (
                                     SELECT 1 FROM outreach o2
                                     WHERE o2.lead_id = l.id AND LOWER(TRIM(o2.message_id)) = LOWER(TRIM(pm.message_id))
                                 )
                                 OR (
                                     pm.account_id = l.assigned_account_id
                                     AND EXISTS (
                                         SELECT 1 FROM outreach o3
                                         WHERE o3.lead_id = l.id
                                           AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o3.subject,''), 'Re: ', ''), 're: ', ''))) =
                                               LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject,''), 'Re: ', ''), 're: ', '')))
                                     )
                                 )
                             )
                           ORDER BY pm.id DESC LIMIT 1
                       ) AS reply_sender_email
                FROM leads l
                LEFT JOIN campaigns c ON l.campaign_id = c.id
                LEFT JOIN email_accounts ea ON l.assigned_account_id = ea.id
                WHERE COALESCE(l.human_handoff, 0) = 1
                  AND COALESCE(l.human_followup_count, 0) < ?
                  AND l.status NOT IN ('won', 'unsubscribed', 'bounced', 'not_interested', 'meeting_booked', 'call_booked', 'skipped_low_quality')
                """,
                (MAX_HUMAN_FOLLOWUPS,),
            ).fetchall()

            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            for row in rows:
                d = dict(row)
                curr_cnt = int(d["human_followup_count"] or 0)
                next_step = curr_cnt + 1
                is_same_day_urgent = (
                    curr_cnt == 0
                    and d.get("status") == "hot_deal_in_progress"
                    and (d.get("latest_reply") or "")
                    and (not d.get("human_last_outbound_at"))
                    and any(tok in str(d.get("latest_reply") or "").lower() for tok in ("call", "time", "schedule", "meet", "talk", "chat", "free today", "tomorrow"))
                )
                req_hours = SAME_DAY_BOOKING_NUDGE_HOURS if is_same_day_urgent else HUMAN_FOLLOWUP_INTERVALS_HOURS.get(next_step, 144.0)

                candidates_dt = [
                    _parse_utc(d.get("human_last_outbound_at")),
                    _parse_utc(d.get("human_last_nudge_at")),
                    _parse_utc(d.get("latest_touch_at")),
                ]
                valid_dts = [dt for dt in candidates_dt if dt is not None]
                if not valid_dts:
                    fallback_created = _parse_utc(d.get("created_at"))
                    if fallback_created is not None:
                        valid_dts = [fallback_created]
                if not valid_dts:
                    continue
                anchor_dt = max(valid_dts)
                elapsed_hours = (now_utc - anchor_dt).total_seconds() / 3600.0
                if elapsed_hours < req_hours:
                    continue

                d["next_step"] = next_step
                d["same_day_booking_urgent"] = is_same_day_urgent
                d["elapsed_days"] = 0 if elapsed_hours < 18 else max(1, int(round(elapsed_hours / 24.0)))
                due_items.append(d)
        finally:
            conn.close()

        notified = 0
        for item in due_items:
            lead_id = item["id"]
            next_step = item["next_step"]
            company = item.get("company_name") or "Prospective Client"
            to_email = item.get("reply_sender_email") or item.get("email") or ""
            inbox = item.get("inbox_email") or "Assigned Gmail inbox"
            subj = item.get("latest_subject") or "Re: Follow-up"
            if not subj.lower().startswith("re:"):
                subj = f"Re: {subj}"

            from core.clean_copywriter import _safe_first_name
            first_hint = _safe_first_name(item.get("decision_maker"), company_name=company)
            if not first_hint and item.get("latest_reply"):
                import re as _re
                reply_clean = _re.split(
                    r"(?:\r?\n\s*(?:on\s+.{5,80}\bwrote:|from:\s+|sent from my\s+|get outlook for\s+|_+|>+))",
                    str(item.get("latest_reply") or ""),
                    maxsplit=1,
                    flags=_re.IGNORECASE,
                )[0]
                sig_m = _re.search(
                    r"(?i:(?:thanks|thank you|regards|best|sincerely|cheers)),?\s*\r?\n+\s*([A-Z][a-z]{2,15})\b",
                    reply_clean,
                )
                if sig_m:
                    first_hint = _safe_first_name(sig_m.group(1), company_name=company)
            from core.campaign_profile import resolve_campaign_profile
            prof_hf = resolve_campaign_profile(
                campaign_id=item.get("campaign_id"),
                icp=item.get("icp_description") or "",
                offer=item.get("offer_description") or "",
                name=item.get("campaign_name") or "",
                strategy_json=item.get("strategy_json"),
            )
            from core.timezone_helper import suggest_two_exact_times_in_prospect_tz
            tz_slots = suggest_two_exact_times_in_prospect_tz(item.get("location") or "")
            if item.get("same_day_booking_urgent"):
                suggested = f"Hey {first_hint or 'there'}, circling back on your note — I can hop on {tz_slots['slots_phrase']} if either works to lock this in today."
            else:
                suggested = _build_suggested_followup(company, next_step, prospect_name_hint=first_hint, mode=prof_hf["mode"])

            final_note = (
                "\n\n<i>This is reminder 5/5—after this I won't prompt you to follow up again unless they reply.</i>"
                if next_step >= MAX_HUMAN_FOLLOWUPS
                else ""
            )
            header = (
                f"🔥 <b>SAME-DAY BOOKING NUDGE ({tz_slots['tz_abbr']}) — {_html.escape(company)}</b>"
                if item.get("same_day_booking_urgent")
                else (
                    f"🙋 <b>FINAL HUMAN FOLLOW-UP ({next_step}/{MAX_HUMAN_FOLLOWUPS}) — {_html.escape(company)}</b>"
                    if next_step >= MAX_HUMAN_FOLLOWUPS
                    else f"🙋 <b>HUMAN FOLLOW-UP ({next_step}/{MAX_HUMAN_FOLLOWUPS}) — {_html.escape(company)}</b>"
                )
            )
            wait_str = "Replied today — confirm same-day slot!" if item.get("same_day_booking_urgent") else f"~{item['elapsed_days']} day(s)"
            msg = (
                f"{header}\n\n"
                f"📥 <b>Send From:</b> <code>{_html.escape(inbox)}</code>\n"
                f"👤 <b>To:</b> {_html.escape(to_email)}\n"
                f"🧵 <b>Thread:</b> {_html.escape(subj)}\n"
                f"🌍 <b>Prospect Time:</b> {tz_slots['local_time_str']} (Suggested: {tz_slots['slots_phrase']})\n"
                f"⏳ <b>Status:</b> {wait_str}\n\n"
                f"💬 <b>Quick Suggested Note:</b>\n<code>{_html.escape(suggested)}</code>"
                f"{final_note}"
            )

            dedup_key = f"human_fup_{lead_id}_{next_step}"
            c_dup = get_connection()
            try:
                already_sent = c_dup.execute("SELECT 1 FROM system_notifications WHERE dedup_key = ? LIMIT 1", (dedup_key,)).fetchone()
            finally:
                c_dup.close()
            if already_sent:
                continue
            sent_ok = await notifier.send_telegram_alert(msg)
            conn_u = get_connection()
            try:
                cur_u = conn_u.cursor()
                if sent_ok:
                    cur_u.execute(
                        """
                        UPDATE leads
                        SET human_followup_count = ?,
                            human_last_nudge_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND COALESCE(human_followup_count, 0) < ?
                        """,
                        (next_step, lead_id, next_step),
                    )
                    cur_u.execute(
                        """
                        INSERT OR IGNORE INTO system_notifications (title, message, channel, dedup_key)
                        VALUES (?, ?, 'human_followup', ?)
                        """,
                        (
                            f"Human Follow-Up ({next_step}/{MAX_HUMAN_FOLLOWUPS}): {company}",
                            f"Send from {inbox} to {to_email} ({subj}): {suggested}",
                            dedup_key,
                        ),
                    )
                    conn_u.commit()
                    notified += 1
                    print(f"[HumanFollowup] Reminded user ({next_step}/{MAX_HUMAN_FOLLOWUPS}) for {company} ({to_email}).")
            except Exception as db_err:
                print(f"[HumanFollowup] DB update error for lead {lead_id}: {db_err}")
            finally:
                conn_u.close()

        return {"notified": notified, "due_checked": len(due_items)}


human_followup_tracker = HumanFollowupTracker()
