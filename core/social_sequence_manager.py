from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.social_copywriter import build_social_touch_copy, validate_social_copy
from core.social_drivers import get_driver_for_platform
from core.social_pool import PLATFORM_DEFAULTS, normalize_platform, social_pool
from core.timezone_helper import get_prospect_local_time
from database import get_connection, get_kill_switch_status, get_social_pause_status, is_social_lead_suppressed


def _is_social_daytime(location: str) -> bool:
    """Restricts social outreach to prospect daytime hours (08:00-19:30 local, Mon-Sat)."""
    try:
        dt, _tz = get_prospect_local_time(location or "United States")
        if dt.weekday() == 6:
            return False
        return 8 <= dt.hour < 20
    except Exception:
        return True


def _record_social_action(
    social_lead_id: int,
    social_account_id: Optional[int],
    platform: str,
    action_type: str,
    step: int,
    body: str,
    target_url: str,
    execution_mode: str,
    status: str,
    angle_tag: str = "",
    error_message: str = "",
) -> int:
    conn = get_connection()
    try:
        cur = conn.cursor()
        sent_sql = "CURRENT_TIMESTAMP" if status == "sent" else "NULL"
        cur.execute(
            f"""
            INSERT INTO social_outreach (
                social_lead_id, social_account_id, platform, action_type, sequence_step,
                message_body, target_url, execution_mode, status, angle_tag, error_message, sent_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {sent_sql})
            """,
            (
                social_lead_id,
                social_account_id,
                platform,
                action_type,
                step,
                body,
                target_url,
                execution_mode,
                status,
                angle_tag,
                error_message[:250],
            ),
        )
        out_id = int(cur.lastrowid)
        if status == "sent":
            if step == 0:
                next_at = (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=3)).isoformat()
                cur.execute(
                    "UPDATE social_leads SET status = 'warming_engaged', assigned_social_account_id = COALESCE(assigned_social_account_id, ?), next_action_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (social_account_id, next_at, social_lead_id),
                )
            elif step >= 4:
                cur.execute(
                    "UPDATE social_leads SET status = 'completed_no_reply', next_action_at = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (social_lead_id,),
                )
            else:
                wait_days = 3 if step < 3 else 4
                next_at = (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=wait_days)).isoformat()
                cur.execute(
                    "UPDATE social_leads SET status = 'contacted', assigned_social_account_id = COALESCE(assigned_social_account_id, ?), next_action_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (social_account_id, next_at, social_lead_id),
                )
        conn.commit()
        return out_id
    finally:
        conn.close()


class SocialSequenceManager:
    """
    Hybrid Automated + Assisted Social Cadence Engine:
    - Phase 0: Pre-DM engagement (visit profile + like post -> wait ~3h)
    - Phase 1-4: Platform-native DM outreach + follow-ups (respecting one_msg_before_accept)
    - Routes paused/unauthenticated accounts cleanly to queued_assisted without losing leads
    """

    async def run_social_wave(
        self,
        platforms: Optional[List[str]] = None,
        offer_mode: str = "flowsentinel",
        limit_per_wave: int = 12,
        enforce_daytime: bool = True,
    ) -> Dict[str, Any]:
        if get_kill_switch_status() or get_social_pause_status():
            return {"status": "paused", "sent": 0, "queued_assisted": 0}

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        plat_filter = [normalize_platform(p) for p in platforms] if platforms else None

        conn = get_connection()
        try:
            q_sql = """
                SELECT sl.*,
                       COALESCE(MAX(CASE WHEN so.status = 'sent' THEN so.sequence_step END), -1) AS max_sent_step,
                       EXISTS(SELECT 1 FROM social_outreach q WHERE q.social_lead_id = sl.id AND q.status = 'queued_assisted') AS has_pending_assisted
                FROM social_leads sl
                LEFT JOIN social_outreach so ON so.social_lead_id = sl.id
                WHERE sl.status IN ('discovered', 'warming_engaged', 'contacted')
                  AND COALESCE(sl.human_handoff, 0) = 0
                  AND (sl.next_action_at IS NULL OR sl.next_action_at <= ?)
                GROUP BY sl.id
                ORDER BY sl.lead_score DESC, sl.id ASC
                LIMIT 80
            """
            leads = [dict(r) for r in conn.execute(q_sql, (now.isoformat(),)).fetchall()]
        finally:
            conn.close()

        sent_count = 0
        queued_assisted = 0
        held_window = 0
        paused_accounts = 0

        for lead in leads:
            if (sent_count + queued_assisted) >= limit_per_wave:
                break
            plat = normalize_platform(lead.get("platform") or "")
            if plat_filter and plat not in plat_filter:
                continue
            if lead.get("has_pending_assisted"):
                continue
            if is_social_lead_suppressed(
                profile_url=lead.get("profile_url", ""),
                handle=lead.get("handle", ""),
                platform=plat,
                linked_lead_id=lead.get("linked_lead_id"),
            ):
                continue
            if enforce_daytime and not _is_social_daytime(lead.get("location") or "United States"):
                held_window += 1
                continue

            max_step = int(lead.get("max_sent_step") if lead.get("max_sent_step") is not None else -1)
            next_step = max_step + 1
            if next_step > 4:
                continue

            # Enforce Instagram/Meta 1-message-before-accept rule (also hold LinkedIn DMs before accept)
            cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])
            if next_step >= 2 and cfg.get("one_msg_before_accept") and int(lead.get("is_connected") or 0) == 0:
                continue
            if plat == "linkedin" and next_step >= 2 and int(lead.get("is_connected") or 0) == 0:
                continue
            if plat == "facebook_page":
                # Facebook Pages strictly prohibit unsolicited cold DMs (0 cold DM); comment/inbound replies only
                if next_step >= 1:
                    continue
                action_cat = "engage"
            else:
                action_cat = "engage" if next_step == 0 else "dm"

            acc = social_pool.get_next_available_account(platform=plat, action_category=action_cat)
            if not acc:
                if plat == "facebook_page" or int(cfg.get("dm_limit", 1)) == 0:
                    continue
                # Check if assisted-only queue fallback makes sense (no automated account needed for draft generation)
                copy_pack = build_social_touch_copy(lead, step=max(1, next_step), offer_mode=offer_mode)
                ok_copy, _ = validate_social_copy(copy_pack["message_body"], max(1, next_step), plat)
                if ok_copy:
                    _record_social_action(
                        lead["id"],
                        None,
                        plat,
                        copy_pack["action_type"],
                        max(1, next_step),
                        copy_pack["message_body"],
                        lead["profile_url"],
                        "assisted",
                        "queued_assisted",
                        angle_tag=copy_pack["angle_tag"],
                    )
                    queued_assisted += 1
                continue

            # Step 0 warm engage via automated driver; for facebook_page never escalate Step 0 into cold DM
            if next_step == 0 and acc.get("execution_mode") == "browser_auto":
                driver = get_driver_for_platform(plat)
                res = await driver.warm_profile(acc, lead)
                if res.get("needs_attention"):
                    social_pool.flag_account_needs_attention(acc["id"], res.get("reason") or "checkpoint")
                    paused_accounts += 1
                    continue
                if res.get("ok"):
                    if res.get("recent_post_snippet"):
                        c_up = get_connection()
                        c_up.execute(
                            "UPDATE social_leads SET recent_post_snippet = ? WHERE id = ?",
                            (res["recent_post_snippet"][:280], lead["id"]),
                        )
                        c_up.commit()
                        c_up.close()
                    social_pool.record_action_and_schedule_timeout(acc["id"])
                    _record_social_action(
                        lead["id"],
                        acc["id"],
                        plat,
                        res.get("action") or "like_post",
                        0,
                        "Pre-DM profile visit & post engagement",
                        lead["profile_url"],
                        "browser_auto",
                        "sent",
                        angle_tag="warm_engage",
                    )
                    sent_count += 1
                continue

            if plat == "facebook_page" or int(cfg.get("dm_limit", 1)) == 0:
                continue

            step_to_send = max(1, next_step)
            copy_pack = build_social_touch_copy(lead, step=step_to_send, offer_mode=offer_mode)
            ok_copy, _qa_err = validate_social_copy(copy_pack["message_body"], step_to_send, plat)
            if not ok_copy:
                continue

            if acc.get("execution_mode") != "browser_auto":
                _record_social_action(
                    lead["id"],
                    acc["id"],
                    plat,
                    copy_pack["action_type"],
                    step_to_send,
                    copy_pack["message_body"],
                    lead["profile_url"],
                    "assisted",
                    "queued_assisted",
                    angle_tag=copy_pack["angle_tag"],
                )
                queued_assisted += 1
                continue

            driver = get_driver_for_platform(plat)
            res = await driver.send_dm(acc, lead, copy_pack["message_body"])
            if res.get("needs_attention"):
                social_pool.flag_account_needs_attention(acc["id"], res.get("reason") or "checkpoint")
                paused_accounts += 1
                _record_social_action(
                    lead["id"],
                    None,
                    plat,
                    copy_pack["action_type"],
                    step_to_send,
                    copy_pack["message_body"],
                    lead["profile_url"],
                    "assisted",
                    "queued_assisted",
                    angle_tag=copy_pack["angle_tag"],
                    error_message=res.get("reason") or "routed_after_checkpoint",
                )
                queued_assisted += 1
                continue

            if res.get("ok"):
                social_pool.record_action_and_schedule_timeout(acc["id"])
                _record_social_action(
                    lead["id"],
                    acc["id"],
                    plat,
                    res.get("action") or copy_pack["action_type"],
                    step_to_send,
                    copy_pack["message_body"],
                    lead["profile_url"],
                    "browser_auto",
                    "sent",
                    angle_tag=copy_pack["angle_tag"],
                )
                sent_count += 1
            elif res.get("assisted_required"):
                _record_social_action(
                    lead["id"],
                    acc["id"],
                    plat,
                    copy_pack["action_type"],
                    step_to_send,
                    copy_pack["message_body"],
                    lead["profile_url"],
                    "assisted",
                    "queued_assisted",
                    angle_tag=copy_pack["angle_tag"],
                    error_message=res.get("reason") or "",
                )
                queued_assisted += 1

        return {
            "status": "completed",
            "sent": sent_count,
            "queued_assisted": queued_assisted,
            "held_outside_daytime": held_window,
            "accounts_paused_for_attention": paused_accounts,
        }

    def get_assisted_queue(self, platform: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        conn = get_connection()
        try:
            plat_sql = "AND so.platform = ?" if platform else ""
            params: tuple = (normalize_platform(platform), limit) if platform else (limit,)
            rows = conn.execute(
                f"""
                SELECT so.*, sl.handle, sl.display_name, sl.company_name, sl.website,
                       sl.profile_url, sl.intent_signal, sl.pre_audit_summary, sl.lead_score
                FROM social_outreach so
                JOIN social_leads sl ON sl.id = so.social_lead_id
                WHERE so.status = 'queued_assisted'
                  {plat_sql}
                ORDER BY sl.lead_score DESC, so.id ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def mark_assisted_sent(self, outreach_id: int, account_id: Optional[int] = None) -> Dict[str, Any]:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM social_outreach WHERE id = ? LIMIT 1", (outreach_id,)).fetchone()
            if not row:
                return {"ok": False, "error": "Not found"}
            r = dict(row)
            eff_acc = account_id or r.get("social_account_id")
            conn.execute(
                """
                UPDATE social_outreach
                SET status = 'sent', social_account_id = COALESCE(?, social_account_id), sent_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (eff_acc, outreach_id),
            )
            step = int(r.get("sequence_step") or 1)
            next_at = (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=3)).isoformat()
            new_st = "completed_no_reply" if step >= 4 else ("warming_engaged" if step == 0 else "contacted")
            conn.execute(
                """
                UPDATE social_leads
                SET status = ?, assigned_social_account_id = COALESCE(?, assigned_social_account_id),
                    next_action_at = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (new_st, eff_acc, None if step >= 4 else next_at, r["social_lead_id"]),
            )
            conn.commit()
        finally:
            conn.close()
        if eff_acc:
            social_pool.record_action_and_schedule_timeout(int(eff_acc))
        return {"ok": True, "outreach_id": outreach_id}


social_sequence_manager = SocialSequenceManager()
