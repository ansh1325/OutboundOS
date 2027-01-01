from typing import Dict, Any, List, Optional
from database import get_connection
from core.account_pool import account_pool


_REAL_HUMAN_POSITIVE_SQL = (
    "l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'trial_active', 'won') "
    "AND NOT EXISTS ("
    "SELECT 1 FROM processed_inbox_messages pm "
    "WHERE LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(l.email)) "
    "AND COALESCE(pm.detected_intent, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE')"
    ") "
    "AND NOT EXISTS ("
    "SELECT 1 FROM outreach o_ack "
    "WHERE o_ack.lead_id = l.id AND o_ack.sequence_step = 99 "
    "AND COALESCE(o_ack.action_taken, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE')"
    ")"
)


class RevOpsIntelligence:
    """
    CRO & Revenue Operations Intelligence Engine:
    Provides real-time pipeline funnel, step-level attribution, lead quality tiering,
    top-converting subject lines, sender fleet health, and executive action items.
    """

    def get_executive_summary(self, campaign_id: Optional[int] = None) -> Dict[str, Any]:
        conn = get_connection()
        try:
            cursor = conn.cursor()

            camp_filter = "WHERE campaign_id = ?" if campaign_id else ""
            params = (campaign_id,) if campaign_id else ()

            # 1. Pipeline Funnel (exclude filtered_invalid pre-flight catches from bounce metrics)
            cursor.execute(f"""
            SELECT
                COUNT(*) AS total_leads,
                SUM(CASE WHEN status IN ('ready_for_outreach', 'audited', 'discovered') THEN 1 ELSE 0 END) AS ready_queue,
                SUM(CASE WHEN status IN ('contacted', 'replied', 'hot_deal_in_progress', 'meeting_booked', 'won', 'completed_no_reply', 'unsubscribed', 'bounced') THEN 1 ELSE 0 END) AS total_contacted,
                SUM(CASE WHEN status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'won') THEN 1 ELSE 0 END) AS total_replied,
                SUM(CASE WHEN status IN ('hot_deal_in_progress', 'meeting_booked', 'won') THEN 1 ELSE 0 END) AS positive_pipeline,
                SUM(CASE WHEN status = 'meeting_booked' THEN 1 ELSE 0 END) AS meetings_booked,
                SUM(CASE WHEN status = 'won' THEN 1 ELSE 0 END) AS won_deals,
                SUM(CASE WHEN status = 'bounced' THEN 1 ELSE 0 END) AS bounced,
                SUM(CASE WHEN status = 'filtered_invalid' THEN 1 ELSE 0 END) AS pre_filtered,
                SUM(CASE WHEN status = 'unsubscribed' THEN 1 ELSE 0 END) AS unsubscribed
            FROM leads
            {camp_filter}
            """, params)
            f_row = dict(cursor.fetchone() or {})

            total_contacted = f_row.get("total_contacted") or 0
            total_replied = f_row.get("total_replied") or 0
            positive_pipeline = f_row.get("positive_pipeline") or 0
            meetings_booked = f_row.get("meetings_booked") or 0
            bounced = f_row.get("bounced") or 0
            unsubscribed = f_row.get("unsubscribed") or 0

            def _pct(num: int, den: int) -> float:
                return round((num / den) * 100.0, 2) if den > 0 else 0.0

            rates = {
                "reply_rate_pct": _pct(total_replied, total_contacted),
                "positive_reply_rate_pct": _pct(positive_pipeline, total_contacted),
                "meeting_book_rate_pct": _pct(meetings_booked, total_contacted),
                "bounce_rate_pct": _pct(bounced, total_contacted),
                "opt_out_rate_pct": _pct(unsubscribed, total_contacted),
            }

            # 2. Lead Quality Tiering in Ready Queue
            cursor.execute(f"""
            SELECT
                SUM(CASE WHEN COALESCE(lead_score, 0) >= 80 THEN 1 ELSE 0 END) AS tier_a,
                SUM(CASE WHEN COALESCE(lead_score, 0) >= 60 AND COALESCE(lead_score, 0) < 80 THEN 1 ELSE 0 END) AS tier_b,
                SUM(CASE WHEN COALESCE(lead_score, 0) < 60 THEN 1 ELSE 0 END) AS tier_c
            FROM leads
            WHERE status IN ('ready_for_outreach', 'audited', 'discovered')
              {f"AND campaign_id = ?" if campaign_id else ""}
            """, params)
            t_row = dict(cursor.fetchone() or {})
            lead_tiers = {
                "tier_a_decision_maker": t_row.get("tier_a") or 0,
                "tier_b_standard": t_row.get("tier_b") or 0,
                "tier_c_low_priority": t_row.get("tier_c") or 0,
            }

            # 3. Sequence Step Attribution (Touches 1-5)
            camp_join_filter = "AND l.campaign_id = ?" if campaign_id else ""
            cursor.execute(f"""
            SELECT
                o.sequence_step,
                COUNT(*) AS sent_count,
                SUM(CASE WHEN l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'won') THEN 1 ELSE 0 END) AS replied_leads,
                SUM(CASE WHEN o.status = 'bounced' THEN 1 ELSE 0 END) AS bounces
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE COALESCE(o.is_warmup, 0) = 0
              AND o.sequence_step BETWEEN 1 AND 5
              AND o.status IN ('sent', 'bounced')
              {camp_join_filter}
            GROUP BY o.sequence_step
            ORDER BY o.sequence_step ASC
            """, params)
            step_attribution: List[Dict[str, Any]] = [
                {
                    "step": r["sequence_step"],
                    "sent": r["sent_count"],
                    "replied_leads": r["replied_leads"],
                    "bounces": r["bounces"],
                }
                for r in cursor.fetchall()
            ]

            # 4. Top Performing Touch-1 Subject Lines (non-warmup)
            cursor.execute(f"""
            SELECT
                o.subject,
                COUNT(*) AS sends,
                SUM(CASE WHEN l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'won') THEN 1 ELSE 0 END) AS replies,
                SUM(CASE WHEN l.status = 'unsubscribed' THEN 1 ELSE 0 END) AS opt_outs
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE COALESCE(o.is_warmup, 0) = 0
              AND o.sequence_step = 1
              AND o.status = 'sent'
              AND o.subject IS NOT NULL AND o.subject != ''
              {camp_join_filter}
            GROUP BY o.subject
            ORDER BY replies DESC, sends DESC
            LIMIT 8
            """, params)
            top_subjects = [dict(r) for r in cursor.fetchall()]

            # 4b. Multi-Armed Bandit Angle Attribution (verified human replies only, excluding form auto-acks)
            cursor.execute(f"""
            SELECT
                o.angle_tag,
                COUNT(*) AS sends,
                SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS replies,
                SUM(CASE WHEN l.status = 'unsubscribed' THEN 1 ELSE 0 END) AS opt_outs
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE COALESCE(o.is_warmup, 0) = 0
              AND o.sequence_step = 1
              AND o.status = 'sent'
              AND o.angle_tag IS NOT NULL AND o.angle_tag != ''
              {camp_join_filter}
            GROUP BY o.angle_tag
            ORDER BY replies DESC, sends DESC
            """, params)
            angle_attribution = []
            for r in cursor.fetchall():
                d = dict(r)
                s = d["sends"] or 0
                rep = d["replies"] or 0
                d["reply_rate_pct"] = round((rep / s) * 100.0, 2) if s > 0 else 0.0
                angle_attribution.append(d)
        finally:
            conn.close()

        # 5. Fleet & Capacity Health
        pool_summary = account_pool.get_pool_summary()

        # 6. CRO Action Recommendations
        recommendations: List[str] = []
        if rates["bounce_rate_pct"] > 3.0:
            recommendations.append("Bounce rate above 3%: tighten MX/SMTP verification and avoid generic catch-all domains.")
        if rates["opt_out_rate_pct"] > 2.5:
            recommendations.append("Opt-out rate above 2.5%: refine ICP targeting and lead with softer curiosity hooks.")
        if lead_tiers["tier_a_decision_maker"] < 10:
            recommendations.append("Tier-A decision-maker buffer is low (<10): run lead replenishment to target personal owner emails.")
        if pool_summary.get("degraded_accounts", 0) > 0:
            recommendations.append(f"{pool_summary['degraded_accounts']} inbox(es) degraded: review /api/accounts/dns-health and keep warmup active.")
        if pool_summary.get("custom_domain_accounts", 0) == 0 and pool_summary.get("total_accounts", 0) > 0:
            recommendations.append("All active senders use freemail addresses: add Workspace/custom business domains with SPF/DKIM/DMARC to lift B2B buyer trust.")
        retired_angles = self.get_retired_angles(min_sends=50, campaign_id=campaign_id)
        if retired_angles:
            recommendations.append(f"Auto-retired {len(retired_angles)} zero-reply angle(s) after >=50 sends: {', '.join(retired_angles[:4])}.")
        if not recommendations:
            recommendations.append("Pipeline, deliverability, and inbox pacing are operating within target CRO thresholds.")

        won_deals = f_row.get("won_deals") or 0
        reverse_funnel_goal = {
            "target_monthly_usd": 1000,
            "baseline_month1_per_client_usd": 97,
            "clients_needed_for_goal": 11,
            "won_deals_current": won_deals,
            "empirical_contacted": total_contacted,
            "empirical_replies": total_replied,
            "empirical_demos": meetings_booked,
            "sample_maturity": "early_data_keep_outreach_running" if total_contacted < 500 or positive_pipeline < 5 else "statistically_active",
        }

        return {
            "funnel": {k: (v or 0) for k, v in f_row.items()},
            "rates": rates,
            "lead_tiers": lead_tiers,
            "step_attribution": step_attribution,
            "angle_attribution": angle_attribution,
            "top_subjects": top_subjects,
            "fleet_health": pool_summary,
            "reverse_funnel_goal": reverse_funnel_goal,
            "recommendations": recommendations,
        }

    def get_winning_angle(self, min_replies: int = 2, campaign_id: Optional[int] = None) -> Optional[str]:
        """Returns highest-converting angle_tag once real human positive replies reach statistical floor."""
        conn = None
        try:
            conn = get_connection()
            cur = conn.cursor()
            camp_sql = "AND l.campaign_id = ?" if campaign_id is not None else ""
            params: List[Any] = []
            if campaign_id is not None:
                params.append(int(campaign_id))
            params.append(min_replies)
            cur.execute(f"""
            SELECT
                o.angle_tag,
                COUNT(*) AS sends,
                SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS replies
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE COALESCE(o.is_warmup, 0) = 0
              AND o.sequence_step = 1
              AND o.status = 'sent'
              AND o.angle_tag IS NOT NULL AND o.angle_tag != ''
              {camp_sql}
            GROUP BY o.angle_tag
            HAVING replies >= ? AND sends >= 10
            ORDER BY (CAST(replies AS REAL) / sends) DESC, replies DESC
            LIMIT 1
            """, params)
            row = cur.fetchone()
            return row["angle_tag"] if row else None
        except Exception:
            return None
        finally:
            if conn is not None:
                conn.close()

    def get_retired_angles(self, min_sends: int = 50, campaign_id: Optional[int] = None) -> List[str]:
        """Retires dead angles with >= min_sends Touch-1 dispatches and zero verified positive human replies."""
        conn = None
        try:
            conn = get_connection()
            cur = conn.cursor()
            camp_sql = "AND l.campaign_id = ?" if campaign_id is not None else ""
            params: List[Any] = []
            if campaign_id is not None:
                params.append(campaign_id)
            params.append(int(min_sends))
            cur.execute(f"""
            SELECT
                o.angle_tag,
                COUNT(*) AS sends,
                SUM(CASE WHEN {_REAL_HUMAN_POSITIVE_SQL} THEN 1 ELSE 0 END) AS human_pos
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE COALESCE(o.is_warmup, 0) = 0
              AND o.sequence_step = 1
              AND o.status = 'sent'
              AND o.angle_tag IS NOT NULL AND o.angle_tag != ''
              {camp_sql}
            GROUP BY o.angle_tag
            HAVING sends >= ? AND COALESCE(human_pos, 0) = 0
            ORDER BY sends DESC
            """, params)
            return [str(r["angle_tag"]) for r in cur.fetchall() if r["angle_tag"]]
        except Exception:
            return []
        finally:
            if conn is not None:
                conn.close()


revops_intel = RevOpsIntelligence()
