from typing import Any, Dict, List, Optional
from database import get_connection
from core.account_pool import account_pool, get_pacific_day_start_utc_str
from core.campaign_profile import resolve_campaign_profile
from core.campaign_media import (
    AUDIENCE_PRESETS,
    extract_campaign_rules,
    list_builtin_media_assets,
    list_campaign_media,
)
from core.revops_intel import _REAL_HUMAN_POSITIVE_SQL


def _pct(num: int, den: int) -> float:
    return round((float(num) / float(den)) * 100.0, 2) if den > 0 else 0.0


class CampaignAnalyticsEngine:
    """
    Aggregates per-campaign & fleet-wide outbound metrics across unlimited campaigns & mail accounts:
    - Lead funnel (`discovered/ready`, `contacted`, `replied`, `positive`, `converted`, `won`, `bounced`, `unsubscribed`)
    - Exact rate KPIs (`delivery_rate_pct`, `bounce_rate_pct`, `reply_rate_pct`, `positive_rate_pct`, `conversion_rate_pct`, `opt_out_rate_pct`)
    - Step 1..5 conversion attribution + Top angles + Assigned inbox capacity
    """

    def get_all_campaigns_analytics(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            cur = conn.cursor()

            campaigns = [dict(r) for r in cur.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()]

            # 1. Lead funnel metrics grouped by campaign_id
            lead_stats_rows = cur.execute(f"""
                SELECT
                    l.campaign_id,
                    COUNT(*) AS total_leads,
                    SUM(CASE WHEN l.status IN ('ready_for_outreach', 'audited', 'discovered') THEN 1 ELSE 0 END) AS ready_queue,
                    SUM(CASE WHEN l.status IN ('contacted', 'replied', 'hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won', 'completed_no_reply', 'unsubscribed', 'bounced') THEN 1 ELSE 0 END) AS contacted,
                    SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS replied_human,
                    SUM(CASE WHEN l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won') THEN 1 ELSE 0 END) AS replied_raw,
                    SUM(CASE WHEN l.status IN ('hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won') THEN 1 ELSE 0 END) AS positive_interested,
                    SUM(CASE WHEN l.status IN ('meeting_booked', 'trial_active', 'won') THEN 1 ELSE 0 END) AS conversions,
                    SUM(CASE WHEN l.status = 'won' THEN 1 ELSE 0 END) AS won_deals,
                    SUM(CASE WHEN l.status = 'bounced' THEN 1 ELSE 0 END) AS bounced_leads,
                    SUM(CASE WHEN l.status = 'unsubscribed' THEN 1 ELSE 0 END) AS unsubscribed_leads,
                    SUM(CASE WHEN l.status = 'completed_no_reply' THEN 1 ELSE 0 END) AS completed_no_reply,
                    SUM(CASE WHEN l.status IN ('filtered_invalid', 'skipped_low_quality') THEN 1 ELSE 0 END) AS pre_filtered
                FROM leads l
                GROUP BY l.campaign_id
            """).fetchall()
            lead_map = {int(r["campaign_id"]): dict(r) for r in lead_stats_rows if r["campaign_id"] is not None}

            # 2. Deal revenue grouped by campaign_id
            rev_rows = cur.execute("""
                SELECT l.campaign_id, COALESCE(SUM(d.deal_value), 0) AS total_value
                FROM dossiers d
                JOIN leads l ON l.id = d.lead_id
                GROUP BY l.campaign_id
            """).fetchall()
            rev_map = {int(r["campaign_id"]): float(r["total_value"] or 0.0) for r in rev_rows if r["campaign_id"] is not None}

            # 3. Email volume grouped by campaign_id & sequence_step
            pt_start = get_pacific_day_start_utc_str()
            step_rows = cur.execute(f"""
                SELECT
                    l.campaign_id,
                    o.sequence_step,
                    SUM(CASE WHEN o.status = 'sent' THEN 1 ELSE 0 END) AS sent_cnt,
                    SUM(CASE WHEN o.status = 'bounced' THEN 1 ELSE 0 END) AS bounce_cnt,
                    SUM(CASE WHEN o.status = 'sent' AND o.sent_at >= ? THEN 1 ELSE 0 END) AS sent_today_cnt
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                WHERE COALESCE(o.is_warmup, 0) = 0
                  AND o.sequence_step BETWEEN 1 AND 5
                GROUP BY l.campaign_id, o.sequence_step
            """, (pt_start,)).fetchall()
            email_map: Dict[int, Dict[str, Any]] = {}
            for r in step_rows:
                if r["campaign_id"] is None:
                    continue
                cid = int(r["campaign_id"])
                slot = email_map.setdefault(cid, {"sent": 0, "bounced": 0, "sent_today": 0, "touch1": 0, "followups": 0, "steps": {}})
                sc = int(r["sent_cnt"] or 0)
                bc = int(r["bounce_cnt"] or 0)
                st = int(r["sent_today_cnt"] or 0)
                step_num = int(r["sequence_step"] or 1)
                slot["sent"] += sc
                slot["bounced"] += bc
                slot["sent_today"] += st
                if step_num == 1:
                    slot["touch1"] += sc
                else:
                    slot["followups"] += sc
                slot["steps"][step_num] = {"step": step_num, "sent": sc, "bounced": bc, "replies": 0, "reply_rate_pct": 0.0}

            # 4. Step reply attribution (highest outbound step touched per human-replied lead)
            reply_step_rows = cur.execute(f"""
                SELECT l.campaign_id, MAX(o.sequence_step) AS last_step
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                WHERE COALESCE(o.is_warmup, 0) = 0
                  AND o.status = 'sent'
                  AND o.sequence_step BETWEEN 1 AND 5
                  AND {_REAL_HUMAN_POSITIVE_SQL}
                GROUP BY l.campaign_id, l.id
            """).fetchall()
            for r in reply_step_rows:
                if r["campaign_id"] is None or r["last_step"] is None:
                    continue
                cid = int(r["campaign_id"])
                st = int(r["last_step"])
                slot = email_map.setdefault(cid, {"sent": 0, "bounced": 0, "sent_today": 0, "touch1": 0, "followups": 0, "steps": {}})
                step_d = slot["steps"].setdefault(st, {"step": st, "sent": 0, "bounced": 0, "replies": 0, "reply_rate_pct": 0.0})
                step_d["replies"] += 1

            # 5. Top performing angles grouped by campaign_id
            angle_rows = cur.execute(f"""
                SELECT
                    l.campaign_id,
                    o.angle_tag,
                    COUNT(*) AS sends,
                    SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS replies
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                WHERE COALESCE(o.is_warmup, 0) = 0
                  AND o.sequence_step = 1
                  AND o.status = 'sent'
                  AND COALESCE(o.angle_tag, '') != ''
                GROUP BY l.campaign_id, o.angle_tag
                ORDER BY replies DESC, sends DESC
            """).fetchall()
            angles_map: Dict[int, List[Dict[str, Any]]] = {}
            for r in angle_rows:
                if r["campaign_id"] is None:
                    continue
                cid = int(r["campaign_id"])
                sends = int(r["sends"] or 0)
                reps = int(r["replies"] or 0)
                angles_map.setdefault(cid, []).append({
                    "angle_tag": r["angle_tag"],
                    "sends": sends,
                    "replies": reps,
                    "reply_rate_pct": _pct(reps, sends),
                })
        finally:
            conn.close()

        pool_summary = account_pool.get_pool_summary()
        pool_accounts = pool_summary.get("accounts", [])

        results: List[Dict[str, Any]] = []
        ov = {
            "total_campaigns": len(campaigns),
            "active_campaigns": 0,
            "paused_campaigns": 0,
            "total_leads": 0,
            "total_ready_queue": 0,
            "total_contacted": 0,
            "total_replied": 0,
            "total_positive": 0,
            "total_conversions": 0,
            "total_won": 0,
            "total_bounced_leads": 0,
            "total_unsubscribed": 0,
            "total_emails_sent": 0,
            "total_emails_bounced": 0,
            "total_sent_today": 0,
            "total_revenue_usd": 0.0,
        }

        for camp in campaigns:
            cid = int(camp["id"])
            prof = resolve_campaign_profile(camp)
            rules = extract_campaign_rules(camp.get("strategy_json"))
            lstat = lead_map.get(cid, {})
            estat = email_map.get(cid, {"sent": 0, "bounced": 0, "sent_today": 0, "touch1": 0, "followups": 0, "steps": {}})

            # Match assigned active non-backup accounts using exact AccountPoolManager isolation rules
            matched_accs = account_pool._filter_accounts_for_pool(
                [a for a in pool_accounts if a.get("status") == "active" and not a.get("is_backup")],
                allowed_account_ids=rules["allowed_account_ids"],
                account_tag=rules["account_tag"],
                allow_shared_fallback=not rules["strict_inbox_isolation"],
            )
            pool_cap = sum(int(a.get("effective_limit") or 0) for a in matched_accs)
            eff_cap = min(pool_cap, rules["daily_cap_override"]) if rules["daily_cap_override"] > 0 else pool_cap

            total_leads = int(lstat.get("total_leads") or 0)
            ready_queue = int(lstat.get("ready_queue") or 0)
            contacted = int(lstat.get("contacted") or 0)
            replied = int(lstat.get("replied_human") or 0)
            replied_raw = int(lstat.get("replied_raw") or 0)
            positive = int(lstat.get("positive_interested") or 0)
            conversions = int(lstat.get("conversions") or 0)
            won = int(lstat.get("won_deals") or 0)
            bounced_leads = int(lstat.get("bounced_leads") or 0)
            unsub = int(lstat.get("unsubscribed_leads") or 0)
            completed = int(lstat.get("completed_no_reply") or 0)
            pre_filtered = int(lstat.get("pre_filtered") or 0)

            emails_sent = int(estat.get("sent") or 0)
            emails_bounced = int(estat.get("bounced") or 0)
            emails_attempted = emails_sent + emails_bounced
            sent_today = int(estat.get("sent_today") or 0)
            revenue_usd = round(rev_map.get(cid, 0.0), 2)

            delivery_rate_pct = _pct(emails_sent, emails_attempted) if emails_attempted > 0 else 100.0
            email_bounce_rate_pct = _pct(emails_bounced, emails_attempted)
            bounce_rate_pct = _pct(bounced_leads, contacted)
            reply_rate_pct = _pct(replied, contacted)
            positive_rate_pct = _pct(positive, contacted)
            conversion_rate_pct = _pct(conversions, contacted)
            opt_out_rate_pct = _pct(unsub, contacted)
            reply_to_conversion_pct = _pct(conversions, replied)

            step_funnel: List[Dict[str, Any]] = []
            for st in range(1, rules["max_cold_touches"] + 1):
                sd = estat["steps"].get(st, {"step": st, "sent": 0, "bounced": 0, "replies": 0})
                s_cnt = int(sd.get("sent") or 0)
                r_cnt = int(sd.get("replies") or 0)
                step_funnel.append({
                    "step": st,
                    "sent": s_cnt,
                    "bounced": int(sd.get("bounced") or 0),
                    "replies": r_cnt,
                    "reply_rate_pct": _pct(r_cnt, s_cnt),
                })

            media_files = list_campaign_media(cid)
            camp_status = str(camp.get("status") or "active").lower()
            if camp_status == "active":
                ov["active_campaigns"] += 1
            elif camp_status == "paused":
                ov["paused_campaigns"] += 1

            health_flag = "healthy"
            if camp_status != "active":
                health_flag = camp_status
            elif email_bounce_rate_pct >= 3.0 or bounce_rate_pct >= 3.0:
                health_flag = "bounce_risk"
            elif contacted >= 50 and reply_rate_pct < 0.5:
                health_flag = "low_reply"

            ov["total_leads"] += total_leads
            ov["total_ready_queue"] += ready_queue
            ov["total_contacted"] += contacted
            ov["total_replied"] += replied
            ov["total_positive"] += positive
            ov["total_conversions"] += conversions
            ov["total_won"] += won
            ov["total_bounced_leads"] += bounced_leads
            ov["total_unsubscribed"] += unsub
            ov["total_emails_sent"] += emails_sent
            ov["total_emails_bounced"] += emails_bounced
            ov["total_sent_today"] += sent_today
            ov["total_revenue_usd"] += revenue_usd

            results.append({
                "id": cid,
                "name": camp.get("name") or f"Campaign #{cid}",
                "offer_description": camp.get("offer_description") or "",
                "icp_description": camp.get("icp_description") or "",
                "target_location": camp.get("target_location") or "",
                "status": camp_status,
                "created_at": camp.get("created_at"),
                "campaign_mode": prof["mode"],
                "rules": rules,
                "health_flag": health_flag,
                "pool": {
                    "inboxes_assigned": len(matched_accs),
                    "account_tag": rules["account_tag"],
                    "pool_daily_capacity": pool_cap,
                    "effective_daily_cap": eff_cap,
                    "sent_today": sent_today,
                },
                "funnel": {
                    "total_leads": total_leads,
                    "ready_queue": ready_queue,
                    "contacted": contacted,
                    "replied": replied,
                    "replied_raw": replied_raw,
                    "auto_acks_filtered": max(0, replied_raw - replied),
                    "positive_interested": positive,
                    "conversions": conversions,
                    "won_deals": won,
                    "completed_no_reply": completed,
                    "bounced_leads": bounced_leads,
                    "unsubscribed_leads": unsub,
                    "pre_filtered": pre_filtered,
                },
                "emails": {
                    "sent": emails_sent,
                    "touch1_sent": int(estat.get("touch1") or 0),
                    "followups_sent": int(estat.get("followups") or 0),
                    "bounced": emails_bounced,
                    "attempted": emails_attempted,
                    "sent_today": sent_today,
                },
                "rates": {
                    "delivery_rate_pct": delivery_rate_pct,
                    "bounce_rate_pct": bounce_rate_pct,
                    "email_bounce_rate_pct": email_bounce_rate_pct,
                    "reply_rate_pct": reply_rate_pct,
                    "positive_rate_pct": positive_rate_pct,
                    "conversion_rate_pct": conversion_rate_pct,
                    "reply_to_conversion_pct": reply_to_conversion_pct,
                    "opt_out_rate_pct": opt_out_rate_pct,
                },
                "revenue_usd": revenue_usd,
                "step_funnel": step_funnel,
                "top_angles": angles_map.get(cid, [])[:5],
                "media_files": media_files,
            })

        tot_att = ov["total_emails_sent"] + ov["total_emails_bounced"]
        overview = {
            **ov,
            "total_revenue_usd": round(ov["total_revenue_usd"], 2),
            "overall_delivery_rate_pct": _pct(ov["total_emails_sent"], tot_att) if tot_att > 0 else 100.0,
            "overall_email_bounce_rate_pct": _pct(ov["total_emails_bounced"], tot_att),
            "overall_bounce_rate_pct": _pct(ov["total_bounced_leads"], ov["total_contacted"]),
            "overall_reply_rate_pct": _pct(ov["total_replied"], ov["total_contacted"]),
            "overall_positive_rate_pct": _pct(ov["total_positive"], ov["total_contacted"]),
            "overall_conversion_rate_pct": _pct(ov["total_conversions"], ov["total_contacted"]),
            "overall_opt_out_rate_pct": _pct(ov["total_unsubscribed"], ov["total_contacted"]),
            "pool_total_accounts": int(pool_summary.get("total_accounts") or 0),
            "pool_active_accounts": sum(1 for a in pool_accounts if a.get("status") == "active" and not a.get("is_backup")),
            "pool_backup_accounts": int(pool_summary.get("backup_accounts") or 0),
            "pool_daily_capacity": int(pool_summary.get("total_capacity_today") or 0),
            "pool_sent_today": int(pool_summary.get("total_sent_today") or 0),
            "tag_breakdown": pool_summary.get("tag_breakdown", {}),
        }

        return {
            "success": True,
            "overview": overview,
            "campaigns": results,
            "presets": AUDIENCE_PRESETS,
            "builtin_media": list_builtin_media_assets(),
        }

    def get_single_campaign_analytics(self, campaign_id: int) -> Optional[Dict[str, Any]]:
        all_data = self.get_all_campaigns_analytics()
        target = next((c for c in all_data["campaigns"] if int(c["id"]) == int(campaign_id)), None)
        if not target:
            return None

        conn = get_connection()
        try:
            cur = conn.cursor()
            subj_rows = cur.execute(f"""
                SELECT
                    o.subject,
                    COUNT(*) AS sends,
                    SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS replies
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                WHERE l.campaign_id = ?
                  AND COALESCE(o.is_warmup, 0) = 0
                  AND o.sequence_step = 1
                  AND o.status = 'sent'
                  AND COALESCE(o.subject, '') != ''
                GROUP BY o.subject
                ORDER BY replies DESC, sends DESC
                LIMIT 10
            """, (int(campaign_id),)).fetchall()
            top_subjects = [
                {
                    "subject": r["subject"],
                    "sends": int(r["sends"] or 0),
                    "replies": int(r["replies"] or 0),
                    "reply_rate_pct": _pct(int(r["replies"] or 0), int(r["sends"] or 0)),
                }
                for r in subj_rows
            ]
        finally:
            conn.close()

        return {
            "success": True,
            "campaign": target,
            "top_subjects": top_subjects,
            "builtin_media": all_data["builtin_media"],
        }


campaign_analytics = CampaignAnalyticsEngine()
