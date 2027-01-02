import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple
from database import get_connection
from core.safe_mailer import safe_mailer
from core.account_pool import account_pool
from core.timezone_helper import (
    evaluate_prospect_send_timing,
    is_within_prospect_business_hours,
    should_hold_for_audience_peak,
)

class SequenceManager:
    """
    Manages the 4-Follow-Up Cold Outreach Cadence (1 Initial + 4 Follow-Ups over 15 Days):
    - Touch 1 (Day 1): Real Fact Opener + Fear Diffused + 1 Company Per Area + 1 Easy Question
    - Touch 2 (Day 3 / Follow-up 1, +2d): Value / Workflow Proof Follow-Up
    - Touch 3 (Day 7 / Follow-up 2, +4d): Zero-Disruption Setup Clarification
    - Touch 4 (Day 11 / Follow-up 3, +4d): Exclusive Area / Quick Check-In
    - Touch 5 (Day 15 / Follow-up 4, +4d): Final Clean Polite Closing Note (archives to completed_no_reply)
    - If ANY reply arrives, the sequence is immediately cancelled for that lead!
    """

    CADENCE_INTERVALS = {
        2: 2,  # Follow-up 1 (Day 3): wait 2 days after Touch 1
        3: 4,  # Follow-up 2 (Day 7): wait 4 days after Touch 2
        4: 4,  # Follow-up 3 (Day 11): wait 4 days after Touch 3
        5: 4,  # Follow-up 4 (Day 15): final follow-up after Touch 4
    }

    _BAD_SUBJ_TOKENS = (
        "main st", "riverside", "maple st", "aurora award", "water regs",
        "turnaround", "congrats on", "noticed your recent", "flood cleanup post",
        "leak response",
    )

    @staticmethod
    def _compute_adaptive_cooldown_seconds(remaining_capacity: int, active_accounts: int) -> int:
        """
        Enforces strict 10-minute (600s) spacing between consecutive sends per inbox.
        Across a weekday 5:00 AM - 12:00 PM (420 min) window, 30 emails/inbox spaced 10 mins apart
        finish in ~290 minutes concurrently across all active inboxes.
        """
        if remaining_capacity <= 0 or active_accounts <= 0:
            return 600
        return 600

    @staticmethod
    def _is_immediate_full_day_burst() -> bool:
        """
        Returns True when activated for today's Pacific date or >=20h elapsed since last send,
        dispatched cleanly inside valid weekday 5:00 AM - 12:00 PM prospect local windows.
        """
        from zoneinfo import ZoneInfo
        from database import get_system_state, set_system_state
        today_pt = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        if (get_system_state("daily_immediate_burst_pt", "") or "").strip() == today_pt:
            return True
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT MAX(sent_at) AS last_sent FROM outreach WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 0"
            ).fetchone()
        finally:
            conn.close()
        last_str = (row["last_sent"] if row else None) or ""
        if not last_str:
            return False
        try:
            last_dt = datetime.fromisoformat(str(last_str).replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            hrs = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600.0
            last_pt = last_dt.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
            if hrs >= 20.0 or (today_pt > last_pt and hrs >= 12.0):
                set_system_state("daily_immediate_burst_pt", today_pt)
                return True
        except Exception:
            pass
        return False

    @classmethod
    def compute_effective_cooldown_seconds(
        cls,
        remaining_capacity: int,
        active_accounts: int,
        explicit_cooldown: Optional[int] = None,
    ) -> int:
        """Single source of truth for per-account cooldown spacing across cadence and Touch 1."""
        if explicit_cooldown is not None:
            return int(explicit_cooldown)
        return cls._compute_adaptive_cooldown_seconds(remaining_capacity, active_accounts)

    @staticmethod
    def _parse_company_intel(raw_intel: Any) -> Optional[Dict[str, Any]]:
        if isinstance(raw_intel, dict):
            return raw_intel
        if isinstance(raw_intel, str) and raw_intel.strip():
            try:
                parsed = json.loads(raw_intel)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return None

    @staticmethod
    def _get_bounced_emails(cursor) -> set:
        """Returns exact lowercase email addresses confirmed bounced on any outreach row."""
        cursor.execute("""
            SELECT DISTINCT LOWER(TRIM(l.email)) AS em
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.status = 'bounced' AND l.email LIKE '%@%'
        """)
        return {str(r["em"]).strip().lower() for r in cursor.fetchall() if r["em"]}

    @staticmethod
    def _get_dead_domains(cursor) -> set:
        """
        Returns custom domains confirmed dead (NXDOMAIN / Null MX / domain_dead_mx / preflight dead DNS)
        or with 2+ distinct bounced/suppressed addresses — never blacklists an entire live domain
        after one remediable 550 5.1.1 individual-mailbox bounce.
        """
        from core.lead_replenisher import FREE_EMAIL_DOMAINS
        dead = set()
        cursor.execute("""
            SELECT l.email, COALESCE(o.error_message, '') AS err
            FROM leads l
            LEFT JOIN outreach o ON o.lead_id = l.id AND o.status = 'bounced'
            WHERE l.status = 'bounced' AND l.email LIKE '%@%'
        """)
        per_dom_emails: Dict[str, set] = {}
        for r in cursor.fetchall():
            em = (r["email"] or "").strip().lower()
            if "@" not in em:
                continue
            dom = em.split("@", 1)[1].strip()
            if not dom or dom in FREE_EMAIL_DOMAINS:
                continue
            err_low = (r["err"] or "").lower()
            if any(tok in err_low for tok in ("nxdomain", "host or domain name not found", "name service error", "no mx", "null mx", "pre-flight mx")):
                dead.add(dom)
            else:
                per_dom_emails.setdefault(dom, set()).add(em)
        for dom, ems in per_dom_emails.items():
            if len(ems) >= 2:
                dead.add(dom)

        cursor.execute("SELECT email, COALESCE(reason, '') AS reason FROM suppression_list WHERE email LIKE '%@%'")
        sup_per_dom: Dict[str, set] = {}
        for r in cursor.fetchall():
            em = (r["email"] or "").strip().lower()
            if "@" not in em:
                continue
            dom = em.split("@", 1)[1].strip()
            if not dom or dom in FREE_EMAIL_DOMAINS:
                continue
            rsn = (r["reason"] or "").lower()
            if any(tok in rsn for tok in ("domain_dead", "dead_mx", "preflight_mx")):
                dead.add(dom)
            else:
                sup_per_dom.setdefault(dom, set()).add(em)
        for dom, ems in sup_per_dom.items():
            if len(ems) >= 2:
                dead.add(dom)
        return dead

    @staticmethod
    def _get_campaign_sent_today_map(cursor) -> Dict[int, int]:
        from core.account_pool import get_pacific_day_start_utc_str
        pt_start = get_pacific_day_start_utc_str()
        rows = cursor.execute(
            """
            SELECT l.campaign_id, COUNT(*) AS cnt
            FROM outreach o
            JOIN leads l ON l.id = o.lead_id
            WHERE o.status = 'sent'
              AND COALESCE(o.is_warmup, 0) = 0
              AND o.sent_at >= ?
            GROUP BY l.campaign_id
            """,
            (pt_start,),
        ).fetchall()
        return {int(r["campaign_id"]): int(r["cnt"]) for r in rows if r["campaign_id"] is not None}

    @staticmethod
    def _has_replied_company_sibling(cursor, campaign_id: Optional[int], thread_group_key: str, lead_id: int) -> bool:
        """Stops cold outreach to colleague siblings once anyone in the same company group engages or opts out."""
        tkey = (thread_group_key or "").strip()
        if not tkey or campaign_id is None:
            return False
        hit = cursor.execute(
            """
            SELECT 1 FROM leads
            WHERE campaign_id = ? AND thread_group_key = ? AND id != ?
              AND status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won', 'unsubscribed')
            LIMIT 1
            """,
            (int(campaign_id), tkey, int(lead_id)),
        ).fetchone()
        return bool(hit)

    @staticmethod
    def _resolve_cc_for_lead(lead_rec: Dict[str, Any], strategy_json: Any) -> Optional[List[str]]:
        """Extracts up to 3 verified CC colleague emails strictly when campaign enables cc_chain multi-threading."""
        from core.campaign_media import extract_campaign_rules
        rules = extract_campaign_rules(strategy_json)
        if not rules.get("multi_thread_enabled") or rules.get("multi_thread_mode") != "cc_chain":
            return None
        raw_cc = lead_rec.get("cc_emails") or "[]"
        try:
            parsed = json.loads(raw_cc) if isinstance(raw_cc, str) else raw_cc
        except Exception:
            parsed = []
        if not isinstance(parsed, list):
            return None
        max_cc = max(0, min(3, int(rules.get("multi_thread_max_contacts", 4) or 4) - 1))
        if max_cc <= 0:
            return None
        clean = [str(x).strip().lower() for x in parsed if isinstance(x, str) and "@" in x]
        return clean[:max_cc] or None

    @staticmethod
    def _handle_dispatch_failure(
        lead_id: int,
        outreach_id: int,
        account_id: Optional[int],
        step: int,
        to_email: str,
        company_name: str,
        res: Dict[str, Any],
    ):
        """Routes SMTP/preflight failures through unified recovery & HealthGate without duplicating cadence code."""
        from core.delivery_recovery import handle_delivery_failure

        raw_err = res.get("error") or "SMTP send failure"
        is_pf = bool(res.get("preflight"))
        rec = handle_delivery_failure(
            lead_id=lead_id,
            outreach_id=outreach_id,
            account_id=None if is_pf else account_id,
            sequence_step=step,
            to_email=to_email,
            raw_error=raw_err,
            via_imap=False,
            is_preflight=is_pf,
        )
        cat = rec.get("category")
        if cat == "sender_blocked":
            print(f"[DeliveryRecovery] 🛡️ Inbox blocked on Touch {step} for {company_name} ({to_email}). Rerouted={rec.get('rerouted')}.")
            if not is_pf and account_id:
                account_pool.evaluate_and_protect_account(account_id)
        elif cat == "soft_bounce_temp":
            print(f"[DeliveryRecovery] ⏳ Soft deferral on Touch {step} for {company_name} ({to_email}): {rec.get('diag')}.")
        elif cat in ("recipient_hard_bounce", "domain_dead"):
            print(f"[DeliveryRecovery] 🛑 Hard bounce ({cat}) for {company_name} ({to_email}). Suppressed cleanly.")
            if not is_pf and account_id:
                account_pool.evaluate_and_protect_account(account_id)

    async def process_active_cadence(self, cooldown_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Runs cadence check and sends due follow-ups based on optimal spacing without holding SQLite locks."""
        from core.lead_replenisher import FREE_EMAIL_DOMAINS, is_clean_lead_email

        conn = get_connection()
        try:
            cursor = conn.cursor()
            # Only get leads that have been contacted and HAVE NOT replied or unsubscribed
            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.status, l.location, l.assigned_account_id, l.campaign_id,
                   l.decision_maker, COALESCE(l.site_signal, '') as site_signal, COALESCE(l.company_intel, '') as company_intel, COALESCE(l.lead_score, 0) as lead_score,
                   COALESCE(l.cc_emails, '[]') as cc_emails, COALESCE(l.thread_group_key, '') as thread_group_key,
                   c.icp_description, c.offer_description, c.name as campaign_name, c.strategy_json,
                   o.id as outreach_id, o.sequence_step, o.subject, o.body, o.sent_at, o.message_id
            FROM leads l
            JOIN campaigns c ON l.campaign_id = c.id
            JOIN outreach o ON l.id = o.lead_id
            WHERE l.status = 'contacted' AND o.status = 'sent' AND c.status = 'active' AND COALESCE(l.human_handoff, 0) = 0
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND NOT EXISTS (SELECT 1 FROM outreach o_b WHERE o_b.lead_id = l.id AND o_b.status = 'bounced')
              AND (SELECT COUNT(*) FROM outreach o_blk WHERE o_blk.lead_id = l.id AND o_blk.status = 'blocked') < 2
            ORDER BY COALESCE(l.lead_score, 0) DESC, o.sequence_step DESC, o.sent_at DESC
            """)
            active_leads = [dict(r) for r in cursor.fetchall()]

            bounced_domains = self._get_dead_domains(cursor)
            bounced_emails = self._get_bounced_emails(cursor)
            camp_sent_map = self._get_campaign_sent_today_map(cursor)
        finally:
            conn.close()

        camp_pending_map: Dict[int, int] = {}

        sent_followups = 0
        held_outside_hours = 0
        held_cooldown = 0
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        pool_pre = account_pool.get_pool_summary()
        active_cnt = max(1, sum(1 for a in pool_pre.get("accounts", []) if a.get("status") == "active"))
        rem_cap_pre = int(pool_pre.get("remaining_capacity", 0) or 0)
        eff_cooldown = self.compute_effective_cooldown_seconds(rem_cap_pre, active_cnt, cooldown_seconds)
        is_catchup = eff_cooldown <= 150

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

        def _exec_write(sql_ops):
            c_w = get_connection()
            try:
                cur_w = c_w.cursor()
                for q_sql, q_params in sql_ops:
                    cur_w.execute(q_sql, q_params)
                c_w.commit()
            finally:
                c_w.close()

        # Evaluate timing across interleaved leads so prospects currently in Peak Reply Windows always send first
        from zoneinfo import ZoneInfo
        from core.campaign_profile import resolve_campaign_profile
        now_pt_cad = datetime.now(ZoneInfo("America/Los_Angeles"))
        immediate_cad = self._is_immediate_full_day_burst()
        late_catchup_cad = immediate_cad or (now_pt_cad.hour >= 12) or (now_pt_cad.hour >= 10 and rem_cap_pre >= active_cnt * 12)
        scored_interleaved = []
        has_peak_fu_peers = False
        _cad_prof_cache: Dict[Tuple[Any, str], Dict[str, Any]] = {}
        for idx_yield, (lead_id, latest) in enumerate(interleaved_leads):
            if idx_yield > 0 and idx_yield % 25 == 0:
                await asyncio.sleep(0)
            _ck = (latest.get("campaign_id"), str(latest.get("strategy_json") or ""))
            prof_pre = _cad_prof_cache.get(_ck)
            if prof_pre is None:
                prof_pre = resolve_campaign_profile(
                    campaign={
                        "id": latest.get("campaign_id"),
                        "icp_description": latest.get("icp_description") or "",
                        "offer_description": latest.get("offer_description") or "",
                        "name": latest.get("campaign_name") or "",
                        "target_location": latest.get("location") or "",
                        "strategy_json": latest.get("strategy_json"),
                    },
                    icp=latest.get("icp_description") or "",
                    offer=latest.get("offer_description") or "",
                    name=latest.get("campaign_name") or "",
                    location=latest.get("location") or "",
                    strategy_json=latest.get("strategy_json"),
                )
                _cad_prof_cache[_ck] = prof_pre
            em_low_pre = (latest.get("email") or "").strip().lower()
            em_dom_pre = em_low_pre.split("@", 1)[1] if "@" in em_low_pre else ""
            if (em_low_pre in bounced_emails) or (em_dom_pre in bounced_domains) or (
                not is_clean_lead_email(
                    em_low_pre,
                    allow_career_roles=prof_pre["allow_career_roles"],
                    allow_global_tlds=prof_pre["allow_global_tlds"],
                    is_restoration=prof_pre["is_restoration"],
                )
            ):
                continue
            last_step_pre = latest["sequence_step"]
            is_due_today = False
            if last_step_pre < prof_pre["max_cold_touches"]:
                try:
                    ls_dt = datetime.fromisoformat(latest["sent_at"].replace("Z", "+00:00"))
                    if ls_dt.tzinfo is not None:
                        ls_dt = ls_dt.astimezone(timezone.utc).replace(tzinfo=None)
                except Exception:
                    ls_dt = now_utc
                req_wait_pre = self.CADENCE_INTERVALS.get(last_step_pre + 1, 3)
                days_pre = (now_utc.date() - ls_dt.date()).days
                hrs_pre = (now_utc - ls_dt).total_seconds() / 3600.0
                is_due_today = days_pre >= req_wait_pre and hrs_pre >= (req_wait_pre * 24 - 6)

            ind_hint = f"{latest.get('icp_description') or ''} {latest.get('campaign_name') or ''} {latest.get('company_name') or ''}"
            timing = evaluate_prospect_send_timing(
                latest.get("location", ""),
                allow_sundays=prof_pre["allow_sundays"],
                industry=ind_hint,
                campaign_id=latest.get("campaign_id"),
                strategy_json=latest.get("strategy_json"),
            )
            if is_due_today and timing.get("tier", 0) >= 2:
                has_peak_fu_peers = True
            scored_interleaved.append((lead_id, latest, timing, prof_pre))
        # Preserve per-account round-robin order within peak (tier>=2) first, then off-peak leads
        scored_interleaved = [
            item for item in scored_interleaved if item[2].get("tier", 0) >= 2
        ] + [
            item for item in scored_interleaved if item[2].get("tier", 0) < 2
        ]

        cad_wave = []
        cad_wave_accs: set = set()
        # Dispatch all active accounts in one wave; bound concurrent SMTP sockets via semaphore so 1000+ pools never exhaust descriptors
        max_wave = max(1, active_cnt)

        async def _flush_cad_wave(has_more: bool = True):
            nonlocal sent_followups
            if not cad_wave:
                return

            smtp_sem = asyncio.Semaphore(max(20, min(64, active_cnt // 8)))

            async def _send_cad_item(item, delay_offset: float):
                async with smtp_sem:
                    if delay_offset > 0:
                        await asyncio.sleep(delay_offset)
                    lid, l_latest, l_draft, l_assigned, l_pref, l_excl, l_in_reply_to, l_prof, l_shared = item
                    from core.campaign_media import resolve_media_for_step
                    media_spec = resolve_media_for_step(
                        l_latest.get("campaign_id"),
                        l_latest.get("strategy_json"),
                        step=int(l_draft.get("sequence_step") or 2),
                    )
                    att_payload = [
                        {**att, "allow_on_cold": True, "media_mode": media_spec["mode"], "caption": media_spec.get("caption", "")}
                        for att in media_spec.get("attachments", [])
                    ]
                    res_s = await safe_mailer.send_plain_email(
                        to_email=l_latest["email"],
                        subject=l_draft["subject"],
                        body=l_draft["body"],
                        in_reply_to=l_in_reply_to,
                        preferred_account_id=l_pref,
                        exclude_account_ids=l_excl,
                        allowed_account_ids=l_prof["allowed_account_ids"],
                        account_tag=l_prof["account_tag"],
                        allow_shared_fallback=l_shared,
                        attachments=att_payload or None,
                        cc_emails=self._resolve_cc_for_lead(l_latest, l_latest.get("strategy_json")),
                    )
                    return item, res_s

            stagger_step = min(0.12, 4.5 / max(1, len(cad_wave))) if len(cad_wave) > 1 else 0.0
            results = await asyncio.gather(
                *[_send_cad_item(it, stagger_step * i) for i, it in enumerate(cad_wave)],
                return_exceptions=True,
            )
            any_sent = False
            for r in results:
                if isinstance(r, Exception):
                    continue
                item, res = r
                lid, l_latest, l_draft, l_assigned, l_pref, _excl, _irt, _pr, _sh = item
                if res.get("success"):
                    used_acc_id = res.get("account_id") or l_pref
                    msg_id = res.get("message_id")
                    ops = [(
                        "UPDATE outreach SET status = 'sent', subject = ?, body = ?, account_id = ?, message_id = COALESCE(?, message_id), sent_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (l_draft["subject"], l_draft["body"], used_acc_id, msg_id, l_draft["id"]),
                    )]
                    if used_acc_id and used_acc_id != l_assigned:
                        ops.append(("UPDATE leads SET assigned_account_id = ? WHERE id = ?", (used_acc_id, lid)))
                    _exec_write(ops)
                    sent_followups += 1
                    any_sent = True
                elif res.get("limit_exceeded"):
                    print(f"[Cadence] ⏳ Account {l_pref} reached Google rolling daily limit. Preserving Touch {l_draft['sequence_step']} for next cycle.")
                elif not res.get("held") or res.get("transient"):
                    self._handle_dispatch_failure(
                        lead_id=lid,
                        outreach_id=l_draft["id"],
                        account_id=res.get("account_id") or l_pref,
                        step=l_draft["sequence_step"],
                        to_email=l_latest["email"],
                        company_name=l_latest["company_name"],
                        res=res,
                    )
            cad_wave.clear()
            cad_wave_accs.clear()
            wave_can_send_cache.clear()
            wave_cooldown_cache.clear()
            if any_sent and has_more:
                await safe_mailer.wait_human_delay(active_accounts=active_cnt, catchup_mode=is_catchup)

        wave_can_send_cache: Dict[Tuple[Any, ...], bool] = {}
        wave_cooldown_cache: Dict[int, bool] = {}

        for lead_idx_c, (lead_id, latest, timing, prof_cad) in enumerate(scored_interleaved):
            if lead_idx_c > 0 and lead_idx_c % 25 == 0:
                await asyncio.sleep(0)
            em_low = (latest.get("email") or "").strip().lower()
            em_dom = em_low.split("@", 1)[1] if "@" in em_low else ""
            if (em_dom in bounced_domains) or (
                not is_clean_lead_email(
                    em_low,
                    allow_career_roles=prof_cad["allow_career_roles"],
                    allow_global_tlds=prof_cad["allow_global_tlds"],
                    is_restoration=prof_cad["is_restoration"],
                )
            ):
                new_status = "bounced" if (em_dom in bounced_domains) else "skipped_low_quality"
                _exec_write([
                    ("UPDATE leads SET status = ? WHERE id = ?", (new_status, lead_id)),
                    ("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,)),
                ])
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

            # Archive once this campaign's touch limit completed cleanly (3 for job_search, 5 = 1+4 follow-ups for B2B)
            if last_step >= prof_cad["max_cold_touches"]:
                print(f"[Cadence] {prof_cad['max_cold_touches']}-touch sequence completed for {latest['company_name']}. Archiving lead.")
                _exec_write([
                    ("UPDATE leads SET status = 'completed_no_reply' WHERE id = ?", (lead_id,)),
                    ("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,)),
                ])
                continue

            next_step = last_step + 1
            required_wait = self.CADENCE_INTERVALS.get(next_step, 3)

            # Ensure both calendar spacing AND elapsed hours (min wait minus 6h tolerance for jitter)
            if days_passed >= required_wait and hours_elapsed >= (required_wait * 24 - 6):
                # Prospect Timezone & Strict Weekday 5 AM - Noon Window Check
                hold_peak, tz_desc = should_hold_for_audience_peak(
                    timing,
                    has_peak_peers=has_peak_fu_peers,
                    allow_late_catchup=late_catchup_cad,
                )
                if hold_peak and immediate_cad and timing.get("tier", 0) >= 1:
                    hold_peak = False
                if hold_peak:
                    held_outside_hours += 1
                    print(f"[Cadence] Holding Touch {next_step} for {latest['company_name']}: {tz_desc}")
                    continue

                assigned_acc_id = latest.get("assigned_account_id")
                allow_shared_c = not bool(prof_cad["strategy"].get("strict_inbox_isolation"))
                if assigned_acc_id:
                    cand_acc = account_pool.get_account_by_id(int(assigned_acc_id))
                    if cand_acc and not account_pool._filter_accounts_for_pool(
                        [cand_acc],
                        allowed_account_ids=prof_cad["allowed_account_ids"],
                        account_tag=prof_cad["account_tag"],
                        allow_shared_fallback=allow_shared_c,
                    ):
                        assigned_acc_id = None
                cs_key = (
                    assigned_acc_id,
                    tuple(sorted(int(x) for x in (prof_cad["allowed_account_ids"] or []))),
                    prof_cad["account_tag"] or "",
                    allow_shared_c,
                )
                if cs_key not in wave_can_send_cache:
                    wave_can_send_cache[cs_key] = safe_mailer.can_send_today(
                        account_id=assigned_acc_id,
                        allowed_account_ids=prof_cad["allowed_account_ids"],
                        account_tag=prof_cad["account_tag"],
                        allow_shared_fallback=allow_shared_c,
                    )
                if not wave_can_send_cache[cs_key]:
                    continue
                if assigned_acc_id:
                    if assigned_acc_id not in wave_cooldown_cache:
                        wave_cooldown_cache[assigned_acc_id] = account_pool.is_account_in_cooldown(
                            assigned_acc_id,
                            min_cooldown_seconds=eff_cooldown,
                        )
                    if wave_cooldown_cache[assigned_acc_id]:
                        held_cooldown += 1
                        continue

                c_r = get_connection()
                try:
                    cur_r = c_r.cursor()
                    # Ironclad pre-send inbound reply guard: never send Touch 2-5 if any reply/auto-ack landed!
                    l_chk = cur_r.execute(
                        "SELECT status, COALESCE(human_handoff, 0) AS hh, LOWER(TRIM(email)) AS em FROM leads WHERE id = ? LIMIT 1",
                        (lead_id,),
                    ).fetchone()
                    has_inbound = cur_r.execute(
                        """
                        SELECT 1 FROM outreach
                        WHERE lead_id = ? AND (status = 'replied' OR sequence_step = 99)
                        LIMIT 1
                        """,
                        (lead_id,),
                    ).fetchone()
                    has_proc_msg = (
                        cur_r.execute(
                            "SELECT 1 FROM processed_inbox_messages WHERE LOWER(TRIM(sender_email)) = ? LIMIT 1",
                            (l_chk["em"],),
                        ).fetchone()
                        if (l_chk and l_chk["em"])
                        else None
                    )
                    if (not l_chk) or (l_chk["status"] != "contacted") or int(l_chk["hh"] or 0) != 0 or has_inbound or has_proc_msg or self._has_replied_company_sibling(cur_r, latest.get("campaign_id"), latest.get("thread_group_key") or "", lead_id):
                        cur_r.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
                        c_r.commit()
                        continue
                    draft_row = cur_r.execute(
                        "SELECT * FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted' ORDER BY id DESC LIMIT 1",
                        (lead_id, next_step),
                    ).fetchone()
                    draft = dict(draft_row) if draft_row else None
                    # Respect deferred/reroute cooldown window before retrying this step
                    if draft and draft.get("retry_after"):
                        try:
                            ra_dt = datetime.fromisoformat(str(draft["retry_after"]).replace("Z", "+00:00"))
                            if ra_dt.tzinfo is not None:
                                ra_dt = ra_dt.astimezone(timezone.utc).replace(tzinfo=None)
                            if ra_dt > now_utc:
                                held_cooldown += 1
                                continue
                        except Exception:
                            pass
                    blocked_accs_rows = cur_r.execute(
                        "SELECT DISTINCT account_id FROM outreach WHERE lead_id = ? AND sequence_step = ? AND account_id IS NOT NULL AND status IN ('blocked', 'deferred')",
                        (lead_id, next_step),
                    ).fetchall()
                    excluded_acc_ids = {int(r["account_id"]) for r in blocked_accs_rows if r["account_id"] is not None}
                    prev_mid = cur_r.execute(
                        "SELECT message_id, account_id FROM outreach WHERE lead_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0 AND message_id IS NOT NULL ORDER BY sequence_step DESC LIMIT 1",
                        (lead_id,),
                    ).fetchone()
                    fallback_mid = prev_mid["message_id"] if prev_mid else None
                    prev_sent_acc = prev_mid["account_id"] if prev_mid else None
                finally:
                    c_r.close()

                # Just-In-Time Dynamic Generation (also regenerates empty body after block/deferral reroute)
                if not draft or not (draft.get("body") or "").strip():
                    stale_id = draft["id"] if draft else None
                    draft = await self.generate_just_in_time_followup(latest, next_step, None, None)
                    if stale_id and draft and draft.get("id") != stale_id:
                        _exec_write([("DELETE FROM outreach WHERE id = ?", (stale_id,))])

                if draft:
                    use_pref_acc = None if (assigned_acc_id in excluded_acc_ids) else assigned_acc_id
                    if use_pref_acc and use_pref_acc in cad_wave_accs:
                        await _flush_cad_wave(has_more=True)
                        if account_pool.is_account_in_cooldown(use_pref_acc, min_cooldown_seconds=eff_cooldown):
                            held_cooldown += 1
                            continue
                    if not use_pref_acc:
                        prefer_custom = float(latest.get("lead_score") or 0) >= 80.0
                        cand_acc = account_pool.get_next_available_account(
                            min_cooldown_seconds=eff_cooldown,
                            exclude_account_ids=excluded_acc_ids | cad_wave_accs,
                            allowed_account_ids=prof_cad["allowed_account_ids"],
                            account_tag=prof_cad["account_tag"],
                            allow_shared_fallback=allow_shared_c,
                            prefer_custom_domain=prefer_custom,
                        )
                        if not cand_acc and cad_wave:
                            await _flush_cad_wave(has_more=True)
                            cand_acc = account_pool.get_next_available_account(
                                min_cooldown_seconds=eff_cooldown,
                                exclude_account_ids=excluded_acc_ids,
                                allowed_account_ids=prof_cad["allowed_account_ids"],
                                account_tag=prof_cad["account_tag"],
                                allow_shared_fallback=allow_shared_c,
                                prefer_custom_domain=prefer_custom,
                            )
                        if not cand_acc:
                            held_cooldown += 1
                            continue
                        use_pref_acc = cand_acc["id"]

                    in_reply_to_id = (
                        (latest.get("message_id") or fallback_mid)
                        if (use_pref_acc and prev_sent_acc == use_pref_acc)
                        else None
                    )

                    from core.sales_qa_gate import sales_qa_gate
                    if any(tok in (draft.get("subject") or "").lower() for tok in self._BAD_SUBJ_TOKENS):
                        city_clean = (latest.get("location") or "your area").split(",")[0].strip().lower()
                        safe_co = (latest.get("company_name") or "your team").strip()
                        if prof_cad["is_restoration"]:
                            draft["subject"] = f"Re: missed water calls in {city_clean}"
                        elif prof_cad["is_job_search"]:
                            draft["subject"] = f"Re: {safe_co} engineering note"
                        else:
                            draft["subject"] = f"Re: quick question for {safe_co}"
                    lead_intel_cad = self._parse_company_intel(latest.get("company_intel"))
                    qa_subj, qa_body, qa_report = await sales_qa_gate.ensure_send_ready(
                        draft["subject"],
                        draft["body"],
                        step=next_step,
                        company_name=latest["company_name"],
                        sender_name=prof_cad["sender_name"],
                        mode=prof_cad["mode"],
                        offer=prof_cad["offer"],
                        icp=prof_cad["icp"],
                        company_intel=lead_intel_cad,
                        max_words_override=prof_cad.get("max_body_words"),
                        preserve_subject_case=bool(prof_cad.get("preserve_subject_case")),
                        max_exclamations=(2 if prof_cad.get("new_year_2027") else 1),
                    )
                    if not qa_report.get("passed"):
                        print(f"[SalesQAGate] 🛑 Blocked & clearing Touch {next_step} draft for {latest['company_name']}: {qa_report.get('issues')}")
                        _exec_write([("UPDATE outreach SET status = 'cancelled', error_message = ? WHERE id = ?", (str(qa_report.get('issues', []))[:180], draft["id"]))])
                        regen_draft = await self.generate_just_in_time_followup(latest, next_step, None, None, skip_llm=True)
                        if regen_draft:
                            r_subj, r_body, r_report = await sales_qa_gate.ensure_send_ready(
                                regen_draft["subject"],
                                regen_draft["body"],
                                step=next_step,
                                company_name=latest["company_name"],
                                sender_name=prof_cad["sender_name"],
                                mode=prof_cad["mode"],
                                offer=prof_cad["offer"],
                                icp=prof_cad["icp"],
                                company_intel=lead_intel_cad,
                                max_words_override=prof_cad.get("max_body_words"),
                                preserve_subject_case=bool(prof_cad.get("preserve_subject_case")),
                                max_exclamations=(2 if prof_cad.get("new_year_2027") else 1),
                            )
                            if r_report.get("passed"):
                                draft = regen_draft
                                qa_subj, qa_body = r_subj, r_body
                            else:
                                _exec_write([("UPDATE outreach SET status = 'cancelled', error_message = ? WHERE id = ?", (str(r_report.get('issues', []))[:180], regen_draft["id"]))])
                                continue
                        else:
                            continue
                    draft["subject"], draft["body"] = qa_subj, qa_body

                    from core.campaign_media import extract_campaign_rules
                    rules_c = extract_campaign_rules(latest.get("strategy_json"))
                    cid_c = latest.get("campaign_id")
                    if cid_c is not None and rules_c["daily_cap_override"] > 0:
                        used_c = camp_sent_map.get(int(cid_c), 0) + camp_pending_map.get(int(cid_c), 0)
                        if used_c >= rules_c["daily_cap_override"]:
                            print(f"[Cadence] Campaign #{cid_c} hit configured daily_cap_override={rules_c['daily_cap_override']}. Holding remaining follow-ups until tomorrow.")
                            continue
                        camp_pending_map[int(cid_c)] = camp_pending_map.get(int(cid_c), 0) + 1

                    print(f"[Cadence] Queueing Touch {next_step} follow-up to {latest['email']} ({latest['company_name']}) via account #{use_pref_acc}...")
                    cad_wave.append((lead_id, latest, draft, assigned_acc_id, use_pref_acc, excluded_acc_ids, in_reply_to_id, prof_cad, allow_shared_c))
                    cad_wave_accs.add(use_pref_acc)
                    if len(cad_wave) >= max_wave:
                        await _flush_cad_wave(has_more=(lead_idx_c < len(scored_interleaved) - 1))

        await _flush_cad_wave(has_more=False)
        return {"followups_sent": sent_followups, "held_outside_hours": held_outside_hours, "held_cooldown": held_cooldown}

    async def run_daily_outreach_cycle(self) -> Dict[str, Any]:
        """
        Master Daily Sending Controller:
        1. Priority 1: Dispatches due follow-up emails (Touch 2, 3, 4, 5).
        2. Priority 2: Fills remaining daily quota across ALL N active accounts with fresh Touch 1 emails.
        3. Priority 3: Polls inboxes via IMAP for prospect replies and halts replied sequences.
        """
        pool_now = account_pool.get_pool_summary()
        active_cnt = max(1, sum(1 for a in pool_now.get("accounts", []) if a.get("status") == "active"))
        rem_cap_now = int(pool_now.get("remaining_capacity", 0) or 0)
        eff_cooldown = self.compute_effective_cooldown_seconds(rem_cap_now, active_cnt)
        is_catchup = eff_cooldown <= 150

        # Step 0: Poll inbound replies FIRST so replied/auto-acked leads cancel follow-ups before Touch 2-5 sends
        from core.imap_poller import imap_poller
        pre_poll_res = await imap_poller.poll_all_accounts(skip_if_recent_seconds=60.0)

        # Step 1: Send due follow-ups first
        followup_results = await self.process_active_cadence(cooldown_seconds=eff_cooldown)
        followups_sent = followup_results.get("followups_sent", 0)
        held_outside_hours = followup_results.get("held_outside_hours", 0)
        held_cooldown = followup_results.get("held_cooldown", 0)

        # Step 2: Fill remaining quota with fresh Touch 1 leads
        from core.lead_replenisher import FREE_EMAIL_DOMAINS, GENERIC_ROLE_PREFIXES, _is_generic_brand, is_blocked_candidate_url, is_clean_lead_email, is_personal_owner_email
        new_leads_sent = 0
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT l.id, l.company_name, l.email, l.location, l.campaign_id, l.decision_maker,
                   COALESCE(l.website, '') as website,
                   COALESCE(l.email_confidence, 0) as email_confidence,
                   COALESCE(l.email_verification_status, '') as email_verification_status,
                   COALESCE(l.site_signal, '') as site_signal, COALESCE(l.company_intel, '') as company_intel, COALESCE(l.lead_score, 0) as lead_score,
                   COALESCE(l.cc_emails, '[]') as cc_emails, COALESCE(l.thread_group_key, '') as thread_group_key,
                   c.icp_description, c.offer_description, c.name as campaign_name, c.strategy_json,
                   o.id as outreach_id, o.subject, o.body, COALESCE(o.action_taken, '') as action_taken
            FROM leads l
            JOIN campaigns c ON l.campaign_id = c.id
            JOIN outreach o ON l.id = o.lead_id
            WHERE l.status IN ('ready_for_outreach', 'audited', 'discovered')
              AND o.sequence_step = 1 AND o.status = 'drafted'
              AND (o.retry_after IS NULL OR o.retry_after <= CURRENT_TIMESTAMP)
              AND l.email != '' AND l.email IS NOT NULL
              AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
              AND NOT EXISTS (SELECT 1 FROM outreach o_b WHERE o_b.lead_id = l.id AND o_b.status = 'bounced')
              AND (SELECT COUNT(*) FROM outreach o_blk WHERE o_blk.lead_id = l.id AND o_blk.status = 'blocked') < 2
              AND c.status = 'active'
              AND COALESCE(l.human_handoff, 0) = 0
            ORDER BY l.lead_score DESC, l.id ASC
            LIMIT ?
            """, (max(500, min(20000, rem_cap_now * 2 + 200)),))
            pending_new_leads = [dict(r) for r in cursor.fetchall()]

            bounced_domains = self._get_dead_domains(cursor)
            bounced_emails = self._get_bounced_emails(cursor)
            camp_sent_map_t1 = self._get_campaign_sent_today_map(cursor)
            engaged_thread_groups = {
                (int(r["campaign_id"]), str(r["thread_group_key"]).strip())
                for r in cursor.execute("""
                    SELECT DISTINCT campaign_id, thread_group_key
                    FROM leads
                    WHERE COALESCE(thread_group_key, '') != ''
                      AND status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won', 'unsubscribed')
                """).fetchall()
                if r["campaign_id"] is not None
            }
        finally:
            conn.close()

        camp_pending_t1: Dict[int, int] = {}

        def _exec_new_write(sql_ops):
            c_w = get_connection()
            try:
                cur_w = c_w.cursor()
                for q_sql, q_params in sql_ops:
                    cur_w.execute(q_sql, q_params)
                c_w.commit()
            finally:
                c_w.close()

        fleet_bounce = account_pool.get_fleet_bounce_metrics()
        strict_bounce_mode = bool(fleet_bounce.get("strict_bounce_shield"))

        # Load any active/won exclusive markets per (campaign_id, lowercase town)
        taken_areas: set = set()
        try:
            c_tk = get_connection()
            for r_tk in c_tk.execute("SELECT campaign_id, location FROM leads WHERE status IN ('won', 'trial_active') AND location IS NOT NULL").fetchall():
                t_city = (str(r_tk["location"] or "").split(",")[0].strip().lower())
                if t_city and len(t_city) >= 3:
                    taken_areas.add((r_tk["campaign_id"], t_city))
            c_tk.close()
        except Exception:
            pass

        def _passes_touch1_presend_shield(lead_rec: Dict[str, Any], prof_rec: Dict[str, Any]) -> bool:
            em_v = (lead_rec.get("email") or "").strip().lower()
            dom_v = em_v.split("@", 1)[1] if "@" in em_v else ""
            if em_v in bounced_emails or dom_v in bounced_domains:
                return False
            if not is_clean_lead_email(
                em_v,
                allow_career_roles=prof_rec["allow_career_roles"],
                allow_global_tlds=prof_rec["allow_global_tlds"],
                is_restoration=prof_rec["is_restoration"],
            ):
                return False
            if prof_rec.get("strict_person_email_only") and not is_personal_owner_email(
                em_v,
                decision_maker=lead_rec.get("decision_maker") or "",
            ):
                return False
            if (not prof_rec.get("strict_person_email_only")) and _is_generic_brand(lead_rec.get("company_name") or ""):
                return False
            web_v = (lead_rec.get("website") or "").strip()
            if web_v and is_blocked_candidate_url(
                web_v,
                allow_global_orgs=prof_rec["allow_global_tlds"],
                is_restoration=prof_rec["is_restoration"],
            ):
                return False
            if prof_rec.get("one_company_per_area") and taken_areas:
                l_city = (str(lead_rec.get("location") or "").split(",")[0].strip().lower())
                if l_city and (lead_rec.get("campaign_id"), l_city) in taken_areas:
                    return False
            tkey_v = (lead_rec.get("thread_group_key") or "").strip()
            if tkey_v and (int(lead_rec.get("campaign_id") or 0), tkey_v) in engaged_thread_groups:
                return False
            v_stat_v = (lead_rec.get("email_verification_status") or "").strip().lower()
            if v_stat_v in ("invalid", "risky_unverified", "mx_only", "risky_catch_all"):
                return False
            if (not (lead_rec.get("body") or "").strip()) and (not v_stat_v) and em_v.startswith(GENERIC_ROLE_PREFIXES):
                return False
            if (not prof_rec["allow_career_roles"]) and v_stat_v and v_stat_v != "verified":
                conf_v = int(lead_rec.get("email_confidence") or 0)
                if em_v.startswith(GENERIC_ROLE_PREFIXES) and conf_v < (75 if strict_bounce_mode else 66):
                    return False
                if strict_bounce_mode and conf_v < 70:
                    return False
            from core.campaign_media import extract_campaign_rules
            rules_rec = extract_campaign_rules(lead_rec.get("strategy_json"))
            if rules_rec["min_lead_score"] > 0 and int(lead_rec.get("lead_score") or 0) < rules_rec["min_lead_score"]:
                return False
            return True

        from zoneinfo import ZoneInfo
        from core.campaign_profile import resolve_campaign_profile
        now_pt_new = datetime.now(ZoneInfo("America/Los_Angeles"))
        immediate_new = self._is_immediate_full_day_burst()
        late_catchup_new = immediate_new or (now_pt_new.hour >= 12) or (now_pt_new.hour >= 10 and rem_cap_now >= active_cnt * 12)
        scored_new_leads = []
        has_peak_new_peers = False
        _t1_prof_cache: Dict[Tuple[Any, str], Dict[str, Any]] = {}
        for idx_t1, lead in enumerate(pending_new_leads):
            if idx_t1 > 0 and idx_t1 % 25 == 0:
                await asyncio.sleep(0)
            _tk = (lead.get("campaign_id"), str(lead.get("strategy_json") or ""))
            prof_new = _t1_prof_cache.get(_tk)
            if prof_new is None:
                prof_new = resolve_campaign_profile(
                    campaign={
                        "id": lead.get("campaign_id"),
                        "icp_description": lead.get("icp_description") or "",
                        "offer_description": lead.get("offer_description") or "",
                        "name": lead.get("campaign_name") or "",
                        "target_location": lead.get("location") or "",
                        "strategy_json": lead.get("strategy_json"),
                    },
                    icp=lead.get("icp_description") or "",
                    offer=lead.get("offer_description") or "",
                    name=lead.get("campaign_name") or "",
                    location=lead.get("location") or "",
                    strategy_json=lead.get("strategy_json"),
                )
                _t1_prof_cache[_tk] = prof_new
            is_sendable_new = _passes_touch1_presend_shield(lead, prof_new)
            ind_hint = f"{lead.get('icp_description') or ''} {lead.get('campaign_name') or ''} {lead.get('company_name') or ''}"
            timing = evaluate_prospect_send_timing(
                lead.get("location", ""),
                allow_sundays=prof_new["allow_sundays"],
                industry=ind_hint,
                campaign_id=lead.get("campaign_id"),
                strategy_json=lead.get("strategy_json"),
            )
            if is_sendable_new and timing.get("tier", 0) >= 2:
                has_peak_new_peers = True
            scored_new_leads.append((lead, timing, prof_new))
        scored_new_leads.sort(key=lambda item: (item[1].get("tier", 0), int(item[0].get("lead_score") or 0)), reverse=True)
        # Round-robin interleave across active campaigns so one high-volume backlog never starves sibling campaigns
        if len({item[0].get("campaign_id") for item in scored_new_leads}) > 1:
            by_camp_rr: Dict[Any, List[Any]] = {}
            for item_rr in scored_new_leads:
                by_camp_rr.setdefault(item_rr[0].get("campaign_id"), []).append(item_rr)
            camp_buckets_rr = sorted(
                by_camp_rr.values(),
                key=lambda b: (b[0][1].get("tier", 0), int(b[0][0].get("lead_score") or 0)),
                reverse=True,
            )
            interleaved_new: List[Any] = []
            max_bucket_len = max(len(b) for b in camp_buckets_rr)
            for idx_rr in range(max_bucket_len):
                for bucket_rr in camp_buckets_rr:
                    if idx_rr < len(bucket_rr):
                        interleaved_new.append(bucket_rr[idx_rr])
            scored_new_leads = interleaved_new

        t1_wave = []
        t1_wave_accs: set = set()
        exhausted_pools: set = set()
        held_pools: set = set()
        waited_pools: set = set()
        max_wave = max(1, active_cnt)

        async def _flush_t1_wave(has_more: bool = True):
            nonlocal new_leads_sent
            if not t1_wave:
                return

            smtp_sem = asyncio.Semaphore(max(20, min(64, active_cnt // 8)))

            async def _send_t1_item(item, delay_offset: float):
                async with smtp_sem:
                    if delay_offset > 0:
                        await asyncio.sleep(delay_offset)
                    ld, acc, excl_a, pr_n, allow_s = item
                    from core.campaign_media import resolve_media_for_step
                    media_spec = resolve_media_for_step(
                        ld.get("campaign_id"),
                        ld.get("strategy_json"),
                        step=1,
                    )
                    att_payload = [
                        {**att, "allow_on_cold": True, "media_mode": media_spec["mode"], "caption": media_spec.get("caption", "")}
                        for att in media_spec.get("attachments", [])
                    ]
                    res_s = await safe_mailer.send_plain_email(
                        to_email=ld["email"],
                        subject=ld["subject"],
                        body=ld["body"],
                        preferred_account_id=acc["id"],
                        exclude_account_ids=excl_a,
                        allowed_account_ids=pr_n["allowed_account_ids"],
                        account_tag=pr_n["account_tag"],
                        allow_shared_fallback=allow_s,
                        attachments=att_payload or None,
                        cc_emails=self._resolve_cc_for_lead(ld, ld.get("strategy_json")),
                    )
                    return item, res_s

            stagger_step = min(0.12, 4.5 / max(1, len(t1_wave))) if len(t1_wave) > 1 else 0.0
            results = await asyncio.gather(
                *[_send_t1_item(it, stagger_step * i) for i, it in enumerate(t1_wave)],
                return_exceptions=True,
            )
            any_sent = False
            for r in results:
                if isinstance(r, Exception):
                    continue
                item, res = r
                ld, acc, _excl_a, _pr_n, _allow_s = item
                if res.get("success"):
                    acc_id = res.get("account_id")
                    msg_id = res.get("message_id")
                    _exec_new_write([
                        ("UPDATE outreach SET status = 'sent', subject = ?, body = ?, account_id = ?, message_id = COALESCE(?, message_id), sent_at = CURRENT_TIMESTAMP WHERE id = ?", (ld["subject"], ld["body"], acc_id, msg_id, ld["outreach_id"])),
                        ("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (acc_id, ld["id"])),
                    ])
                    new_leads_sent += 1
                    any_sent = True
                elif res.get("limit_exceeded"):
                    print(f"[DailyCycle] ⏳ Account {acc['email']} reached Google rolling daily limit. Preserving {ld['company_name']} for next cycle.")
                elif not res.get("held") or res.get("transient"):
                    self._handle_dispatch_failure(
                        lead_id=ld["id"],
                        outreach_id=ld["outreach_id"],
                        account_id=res.get("account_id") or acc["id"],
                        step=1,
                        to_email=ld["email"],
                        company_name=ld["company_name"],
                        res=res,
                    )
            t1_wave.clear()
            t1_wave_accs.clear()
            pool_ok_cache.clear()
            if any_sent and has_more:
                await safe_mailer.wait_human_delay(active_accounts=active_cnt, catchup_mode=is_catchup)

        pool_ok_cache: Dict[Tuple[Any, ...], bool] = {}

        for lead_idx_n, (lead, timing, prof_new) in enumerate(scored_new_leads):
            if lead_idx_n > 0 and lead_idx_n % 25 == 0:
                await asyncio.sleep(0)
            # Final pre-send verification & buyer shield right before Touch 1 dispatch
            if not _passes_touch1_presend_shield(lead, prof_new):
                _exec_new_write([
                    ("UPDATE leads SET status = 'skipped_low_quality' WHERE id = ?", (lead["id"],)),
                    ("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],)),
                ])
                continue

            allow_shared = not bool(prof_new["strategy"].get("strict_inbox_isolation"))
            pool_key = (
                tuple(sorted(int(x) for x in (prof_new["allowed_account_ids"] or []))),
                prof_new["account_tag"] or "",
                allow_shared,
            )
            if pool_key in exhausted_pools or pool_key in held_pools:
                continue

            # Check if accounts in THIS campaign's pool still have capacity today (< effective limit)
            if pool_key not in pool_ok_cache:
                pool_ok_cache[pool_key] = safe_mailer.can_send_today(
                    allowed_account_ids=prof_new["allowed_account_ids"],
                    account_tag=prof_new["account_tag"],
                    allow_shared_fallback=allow_shared,
                )
            if not pool_ok_cache[pool_key]:
                print(f"[DailyCycle] Pool exhausted for campaign #{lead.get('campaign_id')} (tag={prof_new['account_tag'] or 'general'}). Skipping other leads in same pool.")
                exhausted_pools.add(pool_key)
                continue

            # Strict Weekday 5 AM - Noon Local Window Check (immediate burst prioritizes within window only)
            hold_peak, _tz_desc = should_hold_for_audience_peak(
                timing,
                has_peak_peers=has_peak_new_peers,
                allow_late_catchup=late_catchup_new,
            )
            if hold_peak and immediate_new and timing.get("tier", 0) >= 1:
                hold_peak = False
            if hold_peak:
                held_outside_hours += 1
                continue

            # Exclude accounts that already suffered a block/deferral for this lead (plus current wave accounts)
            from core.delivery_recovery import get_blocked_account_ids_for_lead
            excluded_accs = get_blocked_account_ids_for_lead(lead["id"], sequence_step=1)

            prefer_custom_t1 = float(lead.get("lead_score") or 0) >= 80.0
            account = account_pool.get_next_available_account(
                min_cooldown_seconds=eff_cooldown,
                exclude_account_ids=excluded_accs | t1_wave_accs,
                allowed_account_ids=prof_new["allowed_account_ids"],
                account_tag=prof_new["account_tag"],
                allow_shared_fallback=allow_shared,
                prefer_custom_domain=prefer_custom_t1,
            )
            if not account and t1_wave:
                await _flush_t1_wave(has_more=(lead_idx_n < len(scored_new_leads) - 1))
                account = account_pool.get_next_available_account(
                    min_cooldown_seconds=eff_cooldown,
                    exclude_account_ids=excluded_accs,
                    allowed_account_ids=prof_new["allowed_account_ids"],
                    account_tag=prof_new["account_tag"],
                    allow_shared_fallback=allow_shared,
                    prefer_custom_domain=prefer_custom_t1,
                )
            if not account:
                wait_sec = account_pool.get_min_wait_for_available_account(
                    min_cooldown_seconds=eff_cooldown,
                    exclude_account_ids=excluded_accs,
                    allowed_account_ids=prof_new["allowed_account_ids"],
                    account_tag=prof_new["account_tag"],
                    allow_shared_fallback=allow_shared,
                )
                if wait_sec is None:
                    exhausted_pools.add(pool_key)
                    continue
                if pool_key in waited_pools or wait_sec > 45:
                    held_cooldown += 1
                    held_pools.add(pool_key)
                    continue
                waited_pools.add(pool_key)
                sleep_sec = max(wait_sec + 1.5, 5.0)
                print(f"[DailyCycle] Waiting {int(sleep_sec)}s for next account cooldown before dispatching {lead['company_name']}...")
                await asyncio.sleep(sleep_sec)
                account = account_pool.get_next_available_account(
                    min_cooldown_seconds=eff_cooldown,
                    exclude_account_ids=excluded_accs | t1_wave_accs,
                    allowed_account_ids=prof_new["allowed_account_ids"],
                    account_tag=prof_new["account_tag"],
                    allow_shared_fallback=allow_shared,
                    prefer_custom_domain=prefer_custom_t1,
                )
                if not account:
                    held_cooldown += 1
                    held_pools.add(pool_key)
                    continue

            # Regenerate fresh wording when rerouted from a spam-blocked inbox or rescued to a new mailbox
            lead_intel_new = self._parse_company_intel(lead.get("company_intel"))
            if not (lead.get("body") or "").strip() or lead.get("action_taken") in ("REROUTE_AFTER_BLOCK", "RESCUED_ALT_EMAIL"):
                try:
                    from core.clean_copywriter import generate_dynamic_touch1
                    fresh = await generate_dynamic_touch1(
                        company_name=lead["company_name"],
                        city=lead.get("location") or "",
                        decision_maker=lead.get("decision_maker"),
                        lead_idx=int(lead["id"]) + 1,
                        offer=lead.get("offer_description"),
                        icp=lead.get("icp_description"),
                        pitch_angle=lead.get("site_signal") or None,
                        campaign_mode=prof_new["mode"],
                        strategy_json=lead.get("strategy_json"),
                        company_intel=lead_intel_new,
                    )
                    if fresh and fresh.get("body"):
                        lead["subject"] = fresh.get("subject") or lead["subject"]
                        lead["body"] = fresh["body"]
                        _exec_new_write([(
                            "UPDATE outreach SET subject = ?, body = ?, angle_tag = COALESCE(?, angle_tag), action_taken = 'READY_FRESH' WHERE id = ?",
                            (lead["subject"], lead["body"], fresh.get("angle_tag"), lead["outreach_id"]),
                        )])
                except Exception:
                    pass

            from core.sales_qa_gate import sales_qa_gate
            qa_subj, qa_body, qa_report = await sales_qa_gate.ensure_send_ready(
                lead["subject"],
                lead["body"],
                step=1,
                company_name=lead["company_name"],
                sender_name=prof_new["sender_name"],
                mode=prof_new["mode"],
                offer=prof_new["offer"],
                icp=prof_new["icp"],
                company_intel=lead_intel_new,
                max_words_override=prof_new.get("max_body_words"),
                preserve_subject_case=bool(prof_new.get("preserve_subject_case")),
                max_exclamations=(2 if prof_new.get("new_year_2027") else 1),
            )
            if not qa_report.get("passed"):
                print(f"[SalesQAGate] 🛑 Blocked Touch 1 for {lead['company_name']}: {qa_report.get('issues')}")
                regen_ok = False
                if lead.get("action_taken") != "QA_RETRY_1":
                    try:
                        from core.clean_copywriter import generate_dynamic_touch1
                        regen = await generate_dynamic_touch1(
                            company_name=lead["company_name"],
                            city=lead.get("location") or "",
                            decision_maker=lead.get("decision_maker"),
                            lead_idx=int(lead["id"]) + 2,
                            offer=lead.get("offer_description"),
                            icp=lead.get("icp_description"),
                            pitch_angle=lead.get("site_signal") or None,
                            campaign_mode=prof_new["mode"],
                            strategy_json=lead.get("strategy_json"),
                            company_intel=lead_intel_new,
                        )
                        if regen and regen.get("body"):
                            r_subj, r_body, r_rep = await sales_qa_gate.ensure_send_ready(
                                regen.get("subject") or lead["subject"],
                                regen["body"],
                                step=1,
                                company_name=lead["company_name"],
                                sender_name=prof_new["sender_name"],
                                mode=prof_new["mode"],
                                offer=prof_new["offer"],
                                icp=prof_new["icp"],
                                company_intel=lead_intel_new,
                                max_words_override=prof_new.get("max_body_words"),
                                preserve_subject_case=bool(prof_new.get("preserve_subject_case")),
                                max_exclamations=(2 if prof_new.get("new_year_2027") else 1),
                            )
                            if r_rep.get("passed"):
                                _exec_new_write([(
                                    "UPDATE outreach SET subject = ?, body = ?, action_taken = 'READY_FRESH' WHERE id = ?",
                                    (r_subj, r_body, lead["outreach_id"]),
                                )])
                                qa_subj, qa_body = r_subj, r_body
                                regen_ok = True
                    except Exception:
                        pass
                if not regen_ok:
                    _exec_new_write([
                        ("UPDATE leads SET status = 'skipped_low_quality' WHERE id = ?", (lead["id"],)),
                        ("UPDATE outreach SET status = 'cancelled', error_message = ? WHERE id = ?", (str(qa_report.get("issues", []))[:180], lead["outreach_id"])),
                    ])
                    continue
            lead["subject"], lead["body"] = qa_subj, qa_body

            from core.campaign_media import extract_campaign_rules
            rules_t1 = extract_campaign_rules(lead.get("strategy_json"))
            cid_t1 = lead.get("campaign_id")
            if cid_t1 is not None and rules_t1["daily_cap_override"] > 0:
                used_t1 = camp_sent_map_t1.get(int(cid_t1), 0) + camp_pending_t1.get(int(cid_t1), 0)
                if used_t1 >= rules_t1["daily_cap_override"]:
                    print(f"[DailyCycle] Campaign #{cid_t1} hit configured daily_cap_override={rules_t1['daily_cap_override']}. Holding new sends until tomorrow.")
                    continue
                camp_pending_t1[int(cid_t1)] = camp_pending_t1.get(int(cid_t1), 0) + 1

            print(f"[DailyCycle] Queueing Day 1 email to {lead['company_name']} via {account['email']}...")
            t1_wave.append((lead, account, excluded_accs, prof_new, allow_shared))
            t1_wave_accs.add(account["id"])
            if len(t1_wave) >= max_wave:
                await _flush_t1_wave(has_more=(lead_idx_n < len(scored_new_leads) - 1))

        await _flush_t1_wave(has_more=False)

        # Step 3: Run end-of-cycle inbox reply poll (skip if Step 0 just polled)
        poll_res = await imap_poller.poll_all_accounts(skip_if_recent_seconds=60.0)
        pre_replies = int(pre_poll_res.get("new_replies_found", 0) or 0) if isinstance(pre_poll_res, dict) else 0
        post_replies = int(poll_res.get("new_replies_found", 0) or 0) if isinstance(poll_res, dict) else 0
        total_replies_detected = pre_replies + post_replies

        summary = account_pool.get_pool_summary()

        return {
            "followups_sent": followups_sent,
            "new_leads_contacted": new_leads_sent,
            "held_outside_hours": held_outside_hours,
            "held_cooldown": held_cooldown,
            "total_sent_today": summary.get("total_sent_today", followups_sent + new_leads_sent),
            "remaining_daily_capacity": summary.get("remaining_capacity", 0),
            "effective_cooldown_seconds": eff_cooldown,
            "replies_detected": total_replies_detected,
            "accounts_in_pool": summary.get("total_accounts", 0)
        }

    async def generate_just_in_time_followup(self, lead: Dict[str, Any], step: int, cursor, conn, skip_llm: bool = False) -> Optional[Dict[str, Any]]:
        """
        Just-in-Time Dynamic Followup Generator:
        - Generates Touch 2, 3, 4, 5 the exact day it is due using live SecondBrainOS learnings.
        - Never stuffs calls/meetings into prospects before they reply—purely gives helpful reasons to reply.
        - Zero wasted drafts for leads who already replied.
        """
        company = lead.get("company_name", "your team")
        city = (lead.get("location") or "your area").split(",")[0].strip()
        from config import settings
        from core.feedback_loop import second_brain
        from core.llm_client import llm, llm_priority
        from core.clean_copywriter import sanitize_body, _safe_company_greeting, _safe_first_name, JARGON_PHRASES
        from core.campaign_profile import resolve_campaign_profile
        from core.campaign_media import extract_campaign_rules
        rules_fu = extract_campaign_rules(lead.get("strategy_json"))
        fu_rule_parts = []
        if rules_fu.get("why_now_hook"):
            fu_rule_parts.append(f"Why reaching out: {rules_fu['why_now_hook']}")
        if rules_fu.get("proof_of_work"):
            fu_rule_parts.append(f"Proof of work: {rules_fu['proof_of_work']}")
        if rules_fu.get("custom_copy_rules"):
            fu_rule_parts.append(rules_fu["custom_copy_rules"])
        custom_fu_rule = f"\nCAMPAIGN-SPECIFIC RULES: {' | '.join(fu_rule_parts)}" if fu_rule_parts else ""
        profile = resolve_campaign_profile(
            campaign_id=lead.get("campaign_id"),
            icp=lead.get("icp_description") or "",
            offer=lead.get("offer_description") or "",
            name=lead.get("campaign_name") or "",
            location=lead.get("location") or "",
            strategy_json=lead.get("strategy_json"),
        )
        raw_orig_subj = (lead.get("subject") or "").strip()
        if not raw_orig_subj or any(tok in raw_orig_subj.lower() for tok in self._BAD_SUBJ_TOKENS):
            if profile["is_restoration"]:
                orig_subject = f"missed water calls in {city.lower()}"
            elif profile["is_job_search"]:
                orig_subject = f"{company.lower()} engineering team"
            elif profile.get("new_year_2027"):
                orig_subject = f"Happy New Year 2027, {company}"
            else:
                orig_subject = f"{company.lower()} question"
        else:
            orig_subject = raw_orig_subj
        orig_body = (lead.get("body") or "")[:360]
        subject = f"Re: {orig_subject}" if not orig_subject.lower().startswith("re:") else orig_subject
        sender_name = profile["sender_name"]
        is_water = profile["is_restoration"]
        is_job = profile["is_job_search"]
        is_ny27 = bool(profile.get("new_year_2027"))
        heuristics = second_brain.get_second_brain_heuristics(
            campaign_id=lead.get("campaign_id"),
            mode=profile["mode"],
        )
        first_name = _safe_first_name(lead.get("decision_maker"), company_name=company)
        greeting = _safe_company_greeting(company, first_name)
        has_real_co = _safe_company_greeting(company, "") != "Hi there,"
        safe_company = company if has_real_co else "your team"
        site_signal = (lead.get("site_signal") or "").strip()

        if is_water:
            step_goals = {
                2: f"Touch 2 (Follow-up 1, Day 3): Concise 30-50 word human follow-up with ZERO links and ZERO call push - reiterate upfront that nothing changes with their existing phone number or crew routine, briefly note {sender_name} has a 1-minute example for {safe_company}, and end with ONE easy question.",
                3: f"Touch 3 (Follow-up 2, Day 7): Practical 30-50 word note removing implementation fear (sits quietly behind {safe_company}'s current line, zero new crew apps, live in a day) + mention we only partner with one restoration company per area ({city or 'your market'}), ending with ONE easy question.",
                4: f"Touch 4 (Follow-up 3, Day 11): Brief 25-45 word market exclusivity check-in letting {safe_company} know {city or 'their service area'} is still open since we only work with one company per area, ending with ONE simple question.",
                5: f"Touch 5 (Follow-up 4, Day 15 - Final Note): Brief 20-32 word polite closing note (NEVER write 'closing this file') letting {safe_company} know {sender_name} won't keep crowding their inbox and asking if they want to stay on the radar later."
            }
        elif is_job:
            step_goals = {
                2: f"Touch 2: Brief 25-45 word follow-up from candidate {sender_name} to {safe_company}: concisely mention one relevant technical focus ({profile['offer'][:110]}) and ask politely if they're open to taking a quick look at my work or sharing who handles engineering/internship roles.",
                3: f"Touch 3: Respectful 20-35 word final candidate note thanking {safe_company} for their time and letting them know they can reply anytime if an engineering/internship spot opens up later.",
            }
        elif is_ny27:
            step_goals = {
                2: f"Touch 2 (Follow-up 1): Brief, genuine 30-55 word New Year follow-up from {sender_name} (Computer Science & Engineering student & AI consultant) to {safe_company} checking if they spotted the New Year note and asking if there is one manual workflow they want custom AI automation for.",
                3: f"Touch 3 (Follow-up 2): Brief 25-50 word follow-up noting I'm reserving my first 5 business builds at no cost to prove results first around {safe_company}'s bottlenecks so you get more family time & freedom back.",
                4: f"Touch 4 (Follow-up 3): Brief 25-40 word check-in asking if automating an everyday bottleneck inside {safe_company} is worth exploring while an open zero-cost spot remains.",
                5: f"Touch 5 (Follow-up 4 - Final Note): Polite 20-35 word New Year closing note letting {safe_company} know {sender_name} won't keep crowding their inbox and wishing them an amazing 2027."
            }
        elif not is_water:
            offer_clean = profile["offer"][:130]
            step_goals = {
                2: f"Touch 2 (Follow-up 1): Concise 28-50 word B2B follow-up to {safe_company} on {offer_clean} - zero links, address adoption/disruption fear upfront, offer one concrete detail relevant to {profile['icp']} and end with ONE easy question.",
                3: f"Touch 3 (Follow-up 2): Practical 25-45 word note explaining low-lift setup of {offer_clean} with zero workflow disruption and noting we only work with one company per area ({city or 'your area'}), ending with ONE easy question.",
                4: f"Touch 4 (Follow-up 3): Brief 25-40 word check-in letting {safe_company} know their area ({city or 'market'}) exclusivity is still unclaimed if {offer_clean} is worth a look, ending with ONE easy question.",
                5: f"Touch 5 (Follow-up 4 - Final Note): Brief 18-30 word polite closing note letting {safe_company} know {sender_name} won't keep crowding their inbox and leaving the door open."
            }
        goal = step_goals.get(step, list(step_goals.values())[-1])

        body = ""
        if not skip_llm:
            try:
                extra_ban = (
                    ""
                    if is_water
                    else 'NEVER mention missed-call SMS, homeowners, water damage, damage photos, or restoration workflows unless explicitly part of the offer. '
                )
                prompt = f"""
Write a concise, genuine, human follow-up email (25 to 60 words max, including greeting and "- {sender_name}" signature) in the same thread to {safe_company} in {city}.

START WITH GREETING: "{greeting}"
{f"OUR EXACT CAMPAIGN CONTEXT: {profile['offer']}" if not is_water else ""}

WHAT WE PREVIOUSLY SENT ON TOUCH 1:
{orig_body or "(Initial outreach note)"}
{f"\nVERIFIED WEBSITE DETAIL: {site_signal}\n" if site_signal else ""}
STEP GOAL:
{goal}{custom_fu_rule}

{f"SECOND BRAIN ADAPTIVE MEMORY (APPLY WINNERS, AVOID PRUNED):\n{heuristics}" if heuristics else ""}

HUMAN VOICE & UTILITY RULES:
- {extra_ban}CRITICAL: The prospect has NEVER replied yet. NEVER thank them for replying, NEVER say 'I understand you have 24/7 coverage', NEVER assume they declined, and NEVER mention 'Active 2026 web presence'.
- Sound unmistakably like a real person ({sender_name}) typing a brief email on Gmail - plain punctuation (zero unicode em-dashes like '—', normal hyphens '-' or commas only), zero corporate sales jargon, and zero uninvited 10-minute call/Calendly pushes!
- STRICT ZERO-LIE RULE: NEVER invent recent storms, floods, cleanups, dates, or fake stats ("within 60 seconds before they bounce").
- STRICT ZERO-PRICING RULE: NEVER mention pricing, dollar amounts, setup fees, or monthly rates ($497, $99, $97, 1-time setup, one-time setup) in cold emails.
- FORBIDDEN CLICHES: NEVER write "closing this file", "dispatcher is the bottleneck", "Just a quick thought from my end", "since we last spoke", "dial the next shop", "automatic check-in text", "smooth process", "tied up on a job", "walking out the door", "no strings attached", "$4,000-$8,000", "intake log", "capture flow", "photo text-back", "carrier-grade", or "eliminating missed-call revenue".
- Keep to ONE casual question at the end (zero URLs in cold touches) and ALWAYS sign naturally as "- {sender_name}" or "Thanks,\n{sender_name}".
- Return ONLY JSON with key "body".
"""
                from core.sales_qa_gate import FAKE_EVENT_REGEX, PLACEHOLDER_PATTERN
                with llm_priority("low"):
                    llm_res = await llm.generate_json(prompt, "You write clear, brief, high-reply B2B follow-ups (30-65 words max) with zero spam phrases or invented events.")
                raw_body = (llm_res.get("body") or "").strip() if isinstance(llm_res, dict) else ""
                b_low = raw_body.lower()
                has_bad = raw_body.count("?") > 1 or "{" in raw_body or "}" in raw_body or bool(PLACEHOLDER_PATTERN.search(raw_body)) or any(tok in b_low for tok in (
                    "riverside st", "maple st", "main st", "aurora award", "water regs", "you posted",
                    "posted last week", "walking out the door", "no strings attached", "pain right now",
                    "$4,000-$8,000", "$4,000‑$8,000", "thought from my end", "before dialing the next",
                    "dial the next shop", "tied up on a job", "smooth process", "aaron",
                    "recent flood", "flood response", "river road", "storm that flooded", "how our line works",
                    "slips through the cracks", "slip through the cracks", "while a crew is already on site",
                    "software builder", "i am a developer", "i'm a developer", "early test spots", "small tool",
                    "custom demo", "money-back guarantee", "money back guarantee", "visual capture", "visual workflow",
                    "since we last spoke", "our system", "closing this file", "dispatcher is the bottleneck", "within 60 seconds",
                    "plain-text walkthrough", "plain text walkthrough", "plain-text example", "plain-text demo",
                    "$497", "$99", "$97", "1-time setup", "one-time setup", "carrier-grade", "eliminating missed-call revenue",
                    "i understand you've got", "i understand you have 24/7", "thanks for letting me know",
                    "appreciate your reply", "active 2026 web presence", "hope you're doing well",
                    "highlight how", "step goal", "verified website detail",
                ))
                import re as _re
                g_fix = _re.match(r"^(Hi|Hey|Hello|Dear)\s+[^,\n]+,\s+(.+)$", raw_body, _re.IGNORECASE | _re.DOTALL)
                if g_fix and "\n\n" not in raw_body[:60]:
                    sal_line = raw_body.split(",", 1)[0].strip() + ","
                    rem_txt = g_fix.group(2).strip()
                    if rem_txt and rem_txt[0].islower():
                        rem_txt = rem_txt[0].upper() + rem_txt[1:]
                    raw_body = f"{sal_line}\n\n{rem_txt}"
                has_fake_event = bool(FAKE_EVENT_REGEX.search(raw_body))
                has_jargon = any(j in b_low for j in JARGON_PHRASES)
                has_mode_leak = (not is_water) and any(t in b_low for t in ("homeowner", "damage photo", "water damage", "restoration crew"))
                if raw_body and len(raw_body.split()) >= 14 and "calendly" not in b_low and "http" not in b_low and not has_bad and not has_mode_leak and not has_fake_event and not has_jargon:
                    body = sanitize_body(raw_body, max_words=80, sender_name=sender_name)
            except Exception:
                body = ""

        if not body:
            if is_job:
                if step == 2:
                    body = sanitize_body(f"{greeting}\n\nWanted to follow up briefly in case this slipped down your inbox - happy to share a quick link to relevant systems and projects I've built if helpful.\n\nWorth sending that over?\n\n- {sender_name}", max_words=80, sender_name=sender_name)
                else:
                    body = sanitize_body(f"{greeting}\n\nRespect your team's time at {safe_company}, so I won't keep nudging here. Feel free to reach back out anytime if an engineering or internship spot opens up.\n\nThanks,\n{sender_name}", max_words=80, sender_name=sender_name)
            elif is_ny27:
                if step == 2:
                    body = sanitize_body(f"{greeting}\n\nJust following up briefly on my New Year note for {safe_company} - as a Computer Science engineering student building custom AI tools, I'd love to take one repetitive bottleneck off your plate (zero cost among my first 5 businesses).\n\nWorth chatting briefly about what slows your week down most?\n\n- {sender_name}", max_words=100, sender_name=sender_name)
                elif step == 3:
                    body = sanitize_body(f"{greeting}\n\nWanted to check back once for {safe_company} - I build custom automation around your existing workflow so you get more time with your family, and still have spots in my first 5 zero-cost builds.\n\nOpen to a quick note about one workflow?\n\n- {sender_name}", max_words=100, sender_name=sender_name)
                elif step == 4:
                    body = sanitize_body(f"{greeting}\n\nChecking in one last time while a no-cost spot is still open - should custom AI automation stay on the radar for {safe_company} early this year?\n\n- {sender_name}", max_words=100, sender_name=sender_name)
                else:
                    body = sanitize_body(f"{greeting}\n\nWon't keep crowding your inbox at {safe_company} - wishing you and your family a healthy, successful 2027 ahead. Feel free to reply anytime.\n\nBest,\n{sender_name}", max_words=100, sender_name=sender_name)
            elif not is_water:
                offer_bit = (profile["offer"] or "our previous note").strip()[:120]
                area_bit = (city or "").split(",")[0].strip()
                excl_line = f" (we only work with one team per area{f' in {area_bit}' if area_bit else ''})" if profile.get("one_company_per_area", True) else ""
                if step == 2:
                    body = sanitize_body(f"{greeting}\n\nQuick follow-up regarding {offer_bit} - nothing disrupts your existing tools, and I'm happy to share a brief breakdown tailored to {safe_company}.\n\nWant me to send that over?\n\n- {sender_name}", max_words=80, sender_name=sender_name)
                elif step == 3:
                    body = sanitize_body(f"{greeting}\n\nChecking back once on {offer_bit} for {safe_company}{excl_line} - setup takes zero heavy lifting on your team.\n\nWorth exploring, or covered cleanly right now?\n\n- {sender_name}", max_words=80, sender_name=sender_name)
                elif step == 4:
                    body = sanitize_body(f"{greeting}\n\nChecking in before locking in {area_bit or 'this area'} since we only partner with one company per market - should {offer_bit} stay on the radar for {safe_company}?\n\n- {sender_name}", max_words=80, sender_name=sender_name)
                else:
                    body = sanitize_body(f"{greeting}\n\nWon't keep crowding your inbox at {safe_company} - if this comes back up later, feel free to reply anytime.\n\nThanks,\n{sender_name}", max_words=80, sender_name=sender_name)
            elif step == 2:
                v2_pool = [
                    f"{greeting}\n\nQuick follow-up for {safe_company} - your phone number stays the same and crews install nothing new, yet missed callers reply immediately with their street address and damage photo.\n\nWant to see a quick example of how it lands on your cell?\n\n- {sender_name}",
                    f"{greeting}\n\nFollowing up briefly - most crews worry about changing numbers or adding software, so this runs quietly behind {safe_company}'s current line and captures caller address + damage photos automatically.\n\nOpen to seeing the short example?\n\nThanks,\n{sender_name}",
                ]
                body = sanitize_body(v2_pool[int(lead.get("id") or 0) % len(v2_pool)], max_words=80, sender_name=sender_name)
            elif step == 3:
                v3_pool = [
                    f"{greeting}\n\nQuick note on setup for {safe_company}: nothing changes for your techs or callers, and we only work with one restoration company per service area.\n\nOpen to testing how it looks on your phone?\n\nThanks,\n{sender_name}",
                    f"{greeting}\n\nChecking in cleanly - this plugs right behind {safe_company}'s existing phone line with zero apps, and we keep markets exclusive to one local team.\n\nWorth testing a sample text, or already covered live 24/7?\n\n- {sender_name}",
                ]
                body = sanitize_body(v3_pool[int(lead.get("id") or 0) % len(v3_pool)], max_words=80, sender_name=sender_name)
            elif step == 4:
                area_nm = (city or "").split(",")[0].strip() or "your area"
                body = sanitize_body(
                    f"{greeting}\n\nReaching out once more for {safe_company} - since we only partner with one shop in {area_nm}, wanted to check before closing the market out.\n\nStill open to a quick look, or all set with calls right now?\n\n- {sender_name}",
                    max_words=80,
                    sender_name=sender_name,
                )
            else:
                body = sanitize_body(
                    f"{greeting}\n\n{{Won't keep crowding your inbox|Leaving this here}} for {safe_company} - {{if catching after-hours calls ever moves up your list|if overflow call coverage becomes helpful later}}, {{just reply anytime|feel free to reach back out}}.\n\nThanks,\n{sender_name}",
                    max_words=80,
                    sender_name=sender_name,
                )

        c_ins = conn if conn is not None else get_connection()
        try:
            cur_i = c_ins.cursor()
            cur_i.execute("""
            INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status)
            VALUES (?, 'email', ?, ?, ?, 'drafted')
            """, (lead["id"], subject, body, step))
            c_ins.commit()

            draft_id = cur_i.lastrowid
            cur_i.execute("SELECT * FROM outreach WHERE id = ?", (draft_id,))
            row = cur_i.fetchone()
            if not row:
                return None
            if hasattr(row, "keys"):
                return dict(row)
            cols = [c[0] for c in cur_i.description]
            return dict(zip(cols, row))
        finally:
            if conn is None:
                c_ins.close()

sequence_manager = SequenceManager()
