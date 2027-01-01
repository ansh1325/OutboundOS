import json
from datetime import datetime
from typing import Dict, Any, List, Optional
from core.llm_client import llm
from database import get_connection

class SecondBrainOS:
    """
    Autonomous Self-Improvement Engine (Groq Outbound OS):
    Transforms outbound email from random guessing into systematic unit economics:
    - Tracks Emails per Positive Reply & Emails per Booked Call.
    - Identifies winning angles vs dead angles.
    - Synthesizes real prospect objections and evolves the follow-up psychology.
    - Feeds winning patterns directly into the Copywriter on every cycle.
    """

    def calculate_funnel_metrics(self, campaign_id: Optional[int] = None) -> Dict[str, Any]:
        """Calculates systematic outbound unit economics."""
        conn = get_connection()
        try:
            cursor = conn.cursor()

            # 1. Total emails sent (excluding peer warmup)
            camp_filter = "AND l.campaign_id = ?" if campaign_id else ""
            params = (campaign_id,) if campaign_id else ()

            cursor.execute(f"""
            SELECT COUNT(o.id) as total_sent,
                   SUM(CASE WHEN o.sequence_step = 1 THEN 1 ELSE 0 END) as step_1_sent,
                   SUM(CASE WHEN o.sequence_step = 2 THEN 1 ELSE 0 END) as step_2_sent,
                   SUM(CASE WHEN o.sequence_step >= 3 THEN 1 ELSE 0 END) as followups_sent
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.status = 'sent' AND o.is_warmup = 0 {camp_filter}
            """, params)
            sent_row = cursor.fetchone()
            total_sent = int(sent_row["total_sent"] or 0) if sent_row else 0
            step_1_sent = int(sent_row["step_1_sent"] or 0) if sent_row else 0
            step_2_sent = int(sent_row["step_2_sent"] or 0) if sent_row else 0
            followups_sent = int(sent_row["followups_sent"] or 0) if sent_row else 0

            # 2. Total replies & positive replies (excluding auto-form/ticket receipts so metrics stay real)
            cursor.execute(f"""
            SELECT COUNT(l.id) as total_replies,
                   SUM(CASE WHEN lower(l.status) IN ('replied', 'interested', 'meeting_booked', 'trial_active', 'call_booked', 'hot_deal_in_progress', 'won') THEN 1 ELSE 0 END) as positive_replies,
                   SUM(CASE WHEN lower(l.status) IN ('meeting_booked', 'trial_active', 'call_booked', 'won') THEN 1 ELSE 0 END) as bookings
            FROM leads l
            WHERE l.status IN ('replied', 'interested', 'meeting_booked', 'trial_active', 'call_booked', 'hot_deal_in_progress', 'won', 'not_interested')
              AND NOT EXISTS (
                  SELECT 1 FROM outreach o_ack
                  WHERE o_ack.lead_id = l.id AND o_ack.sequence_step = 99
                    AND COALESCE(o_ack.action_taken, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE')
              ) {camp_filter.replace('AND l.campaign_id', 'AND campaign_id')}
            """, params)
            rep_row = cursor.fetchone()
            total_replies = int(rep_row["total_replies"] or 0) if rep_row else 0
            positive_replies = int(rep_row["positive_replies"] or 0) if rep_row else 0
            bookings = int(rep_row["bookings"] or 0) if rep_row else 0
        finally:
            conn.close()

        # 3. Compute Unit Ratios (Like the reel: "For every X emails -> 1 positive reply, for every Y emails -> 1 booking")
        emails_per_positive_reply = round(total_sent / positive_replies, 1) if positive_replies > 0 else 0
        emails_per_booking = round(total_sent / bookings, 1) if bookings > 0 else 0
        reply_to_booking_rate = round((bookings / positive_replies) * 100, 1) if positive_replies > 0 else 0.0

        return {
            "total_sent": total_sent,
            "step_1_sent": step_1_sent,
            "step_2_sent": step_2_sent,
            "followups_sent": followups_sent,
            "total_replies": total_replies,
            "positive_replies": positive_replies,
            "bookings": bookings,
            "unit_economics": {
                "emails_per_positive_reply": f"1 in {emails_per_positive_reply}" if emails_per_positive_reply else "Baseline target: 1 in 100-200",
                "emails_per_booking": f"1 in {emails_per_booking}" if emails_per_booking else "Baseline target: 1 in 300-500",
                "reply_to_booking_conversion": f"{reply_to_booking_rate}%" if positive_replies > 0 else "Pending replies",
                "systematic_status": "Calibrated" if total_sent >= 100 else "Initial calibration phase"
            }
        }

    async def evolve_second_brain(self, campaign_id: Optional[int] = None) -> Dict[str, Any]:
        """
        Feeds campaign-isolated empirical telemetry to Groq 120B to evolve SecondBrainOS:
        - Skips noisy idle cycles until >=2 new replies OR >=100 new cold sends occurred.
        - Extracts which step & angle earned real replies and synthesizes validated objection handlers.
        """
        from database import get_system_state, set_system_state
        metrics = self.calculate_funnel_metrics(campaign_id)
        total_sent_now = int(metrics.get("total_sent", 0) or 0)
        total_rep_now = int(metrics.get("total_replies", 0) or 0)
        prev_sent = int(get_system_state(f"brain_eval_sent_{campaign_id or 'all'}", "0") or 0)
        prev_rep = int(get_system_state(f"brain_eval_rep_{campaign_id or 'all'}", "0") or 0)
        if prev_sent > 0 and (total_rep_now - prev_rep) < 2 and (total_sent_now - prev_sent) < 100:
            return {"metrics": metrics, "skipped": "insufficient_new_telemetry", "timestamp": datetime.now().isoformat()}

        conn = get_connection()
        try:
            cursor = conn.cursor()
            camp_sql = "AND l.campaign_id = ?" if campaign_id is not None else ""
            camp_params = (campaign_id,) if campaign_id is not None else ()

            # 1. Fetch actual winning emails & exact prospect reply snippets (campaign-isolated)
            cursor.execute(f"""
            SELECT o.sequence_step, o.subject, o.body, l.company_name, l.status
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.status = 'sent' AND o.is_warmup = 0 AND o.sequence_step BETWEEN 1 AND 5
              AND l.status IN ('replied', 'interested', 'meeting_booked', 'call_booked', 'hot_deal_in_progress')
              {camp_sql}
            ORDER BY o.id DESC LIMIT 10
            """, camp_params)
            winning_samples = [dict(r) for r in cursor.fetchall()]

            cursor.execute(f"""
            SELECT o.reply_snippet, o.body as ai_reply, l.company_name, l.status
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.sequence_step = 99 AND o.reply_snippet IS NOT NULL AND o.reply_snippet != ''
              {camp_sql}
            ORDER BY o.id DESC LIMIT 10
            """, camp_params)
            real_reply_quotes = [dict(r) for r in cursor.fetchall()]

            # 2. Fetch ignored / no-reply / unsubscribed emails so weak patterns get pruned
            cursor.execute(f"""
            SELECT o.sequence_step, o.subject, o.body, l.company_name, l.status
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.status = 'sent' AND o.is_warmup = 0 AND o.sequence_step BETWEEN 1 AND 5
              AND l.status IN ('contacted', 'completed_no_reply', 'unsubscribed')
              {camp_sql}
            ORDER BY o.id DESC LIMIT 12
            """, camp_params)
            ignored_samples = [dict(r) for r in cursor.fetchall()]

            # 3. Fetch reply count breakdown by step
            cursor.execute(f"""
            SELECT o.sequence_step, COUNT(*) as sent_cnt,
                   SUM(CASE WHEN l.status IN ('replied', 'interested', 'meeting_booked', 'call_booked', 'hot_deal_in_progress') THEN 1 ELSE 0 END) as reply_cnt
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.status = 'sent' AND o.is_warmup = 0 AND o.sequence_step BETWEEN 1 AND 5
              {camp_sql}
            GROUP BY o.sequence_step
            ORDER BY o.sequence_step ASC
            """, camp_params)
            step_performance = [dict(r) for r in cursor.fetchall()]

            # 3b. Track which small tasks / created resources convert replies into meetings
            cursor.execute(f"""
            SELECT COALESCE(o.action_taken, 'NONE') as action_taken, COUNT(*) as times_used,
                   SUM(CASE WHEN l.status IN ('meeting_booked', 'call_booked', 'hot_deal_in_progress', 'won') THEN 1 ELSE 0 END) as bookings_or_hot
            FROM outreach o
            JOIN leads l ON o.lead_id = l.id
            WHERE o.sequence_step = 99 AND o.status = 'replied'
              {camp_sql}
            GROUP BY COALESCE(o.action_taken, 'NONE')
            ORDER BY bookings_or_hot DESC, times_used DESC
            """, camp_params)
            action_performance = [dict(r) for r in cursor.fetchall()]

            # 4. Fetch active campaign details and resolve profile mode
            camp_info = {}
            if campaign_id:
                cursor.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,))
                c_row = cursor.fetchone()
                if c_row:
                    camp_info = dict(c_row)

            from core.campaign_profile import resolve_campaign_profile
            profile = resolve_campaign_profile(campaign=camp_info, campaign_id=campaign_id)
            eff_mode = profile["mode"]
            eff_offer = profile["offer"]
            eff_icp = profile["icp"]

            # Ensure per-campaign & per-mode isolation columns exist on second_brain_memory
            for col_sql in (
                "ALTER TABLE second_brain_memory ADD COLUMN campaign_id INTEGER",
                "ALTER TABLE second_brain_memory ADD COLUMN campaign_mode TEXT DEFAULT 'missed_call_restoration'",
            ):
                try:
                    cursor.execute(col_sql)
                except Exception:
                    pass
        finally:
            conn.close()

        if profile["is_job_search"]:
            mode_guidance = (
                f"- Campaign Type: Engineering Job / Internship Outreach (Candidate: {profile['sender_name']}). "
                f"Background/Focus: {eff_offer}. Target: {eff_icp}.\n"
                "- Cold emails must sound like a credible developer/builder reaching out directly—zero agency pricing, zero missed-call pitches, zero pushy CTAs.\n"
                "- Once a hiring manager/founder replies, share concrete project/GitHub proof cleanly if relevant and keep tone concise and respectful."
            )
            fallback_insights = {
                "winning_hooks": [
                    "Connect a concrete system or project you built directly to the team's product or engineering stack",
                    "Keep follow-ups concise and low-ego, offering a quick repo or live walkthrough link only if helpful",
                ],
                "pruned_patterns": [
                    "Never use B2B agency sales phrasing, pricing anchors, or pushy meeting demands in candidate outreach",
                    "Stop opening with generic flattery instead of specific product or technical relevance",
                ],
                "top_objection_handled": {
                    "objection": "We are not actively hiring for that exact role right now",
                    "rebuttal": "Totally understand—appreciate the reply. Happy to stay connected or jump on a small project/trial task whenever bandwidth opens up.",
                },
                "copy_directives": "Keep candidate notes brief, specific to the company's engineering focus, and grounded in concrete shipped work.",
            }
        elif profile["is_general_b2b"]:
            mode_guidance = (
                f"- Campaign Type: Custom B2B Outreach | Offer: {eff_offer} | ICP: {eff_icp}.\n"
                "- NEVER mention missed-call SMS, homeowners, water damage, damage photos, or $497+$99/mo unless explicitly part of the campaign offer above.\n"
                "- Once a prospect replies, answer clearly in plain text around the campaign's actual offer and move low-friction toward a short intro call."
            )
            fallback_insights = {
                "winning_hooks": [
                    "Ask a sharp, specific operational question tied directly to the prospect's ICP bottleneck without pitching calls upfront",
                    "Rotate plain-spoken angles across touches instead of repeating Touch 1 wording",
                ],
                "pruned_patterns": [
                    "Do not stuff calendar links or pushy meeting demands into cold emails before a prospect replies",
                    "Stop sending generic buzzword claims without a concrete, relatable operational hook",
                ],
                "top_objection_handled": {
                    "objection": "We already handle this in-house right now",
                    "rebuttal": "Makes complete sense—we mostly help teams take repetitive manual load off their current workflow without replacing what already works.",
                },
                "copy_directives": "Keep copy concise, anchored strictly to the campaign offer and ICP vocabulary, and end Touch 1 with one easy question.",
            }
        else:
            mode_guidance = (
                f"- Campaign Type: 24/7 Missed-Call & Emergency Intake | Offer: {eff_offer} | ICP: {eff_icp}.\n"
                "- Once a prospect replies/engages, answer clearly in plain text (never quote pricing on the first ask; only share flexible baseline pricing if they insist a second time) and proactively use created resources (walkthrough video, custom branded intake mockup, live website intake check, or partner brief) ONLY when it removes friction and moves them toward a 15-min meeting."
            )
            fallback_insights = {
                "winning_hooks": [
                    "Ask a concrete operational question about after-hours overflow routing without pitching calls",
                    "Keep follow-ups short and varied—highlight caller drop-off during job-site hours rather than repeating Touch 1",
                ],
                "pruned_patterns": [
                    "Do not stuff Calendly links or call requests into cold follow-ups before a prospect replies",
                    "Stop repeating identical 'Saw your crew handles...' wording across every batch if reply rate is flat",
                ],
                "top_objection_handled": {
                    "objection": "We already use an answering service or forward to an on-call phone",
                    "rebuttal": "Answering services often leave stressed homeowners on hold; immediate SMS capture grabs their address and damage details right away so your on-call tech calls back with full context.",
                },
                "copy_directives": "Rotate fresh operational hooks across new leads, vary subject styles instead of identical prefixes, and never ask for a call on unread cold sequences.",
            }

        prompt = f"""
You are the adaptive Second Brain OS for an autonomous outbound engine.
NOTHING in copy or positioning is fixed—only double down on angles, subject styles, and closing resources that earn real replies and bookings, and prune anything ignored or pushy.

CRITICAL OUTBOUND PHILOSOPHY:
- Cold emails (Touch 1-5 BEFORE a prospect replies) must NEVER push calendar links, attach files, claim unverified results, or clone the same repetitive survey sentence across inboxes. Their job is rotating fresh, specific, plain-spoken hooks that give a busy recipient an effortless, zero-pressure reason to reply.
{mode_guidance}
- Never invent unverified statistics, benchmarks, fake street names (e.g. 'Riverside St.', 'Maple St.'), fake social media posts ('saw your post'), or numerical claims (do NOT fabricate percentages, lead counts, or dollar estimates) in winning_hooks, rebuttals, or copy_directives.
- Never save meta-bans on harmless preview/example questions ("two-line look", "quick preview", "custom example") that contradict Touch 1/2 CTAs.

TELEMETRY & EMPIRICAL PERFORMANCE:
- Metrics: {json.dumps(metrics)}
- Per-Step Reply Breakdown: {json.dumps(step_performance)}
- Reply Closing Action Breakdown: {json.dumps(action_performance)}
- WINNING SENT EMAILS (Got Real Replies): {json.dumps(winning_samples[:5])}
- ACTUAL PROSPECT REPLY QUOTES: {json.dumps(real_reply_quotes[:5])}
- IGNORED / NO-REPLY / UNSUBSCRIBED EMAILS: {json.dumps(ignored_samples[:5])}
- Focus: {eff_icp} (Offer: {eff_offer})

TASK (SELF-IMPROVEMENT SYNTHESIS):
1. Identify 2 "winning_hooks": specific angles, subjects, or peer questions empirically earning replies (or if 0 replies yet, craft 2 distinct exploratory hypotheses testing new operational angles instead of repeating ignored wording). Zero fabricated stats.
2. Identify 2 "pruned_patterns": specific phrasing, hype, repetitive wording, or call-pushing habits from IGNORED samples to stop using immediately.
3. Synthesize "top_objection_handled": real prospect hesitation or likely friction + a calm, non-pushy plain-text response aligned strictly with the campaign offer above (zero invented stats, zero uninvited calendar links).
4. Formulate "copy_directives": concrete instruction changing how the next batch of cold Touch 1 and Touch 2-5 follow-ups should be written (zero cold calendar links, zero fabricated stats).

Return a valid JSON object with EXACT keys:
- "winning_hooks": list of 2 strings
- "pruned_patterns": list of 2 strings
- "top_objection_handled": {{"objection": string, "rebuttal": string}}
- "copy_directives": string
"""

        system_prompt = "You are an empirical outbound optimizer. Keep only what earns human replies, prune what gets ignored, never fabricate statistics, and stay 100% faithful to the campaign offer and ICP. Return valid JSON."

        try:
            learning_insights = await llm.generate_json(prompt, system_prompt)
            if not isinstance(learning_insights, dict) or "winning_hooks" not in learning_insights:
                raise ValueError("Sparse learning response")
        except Exception:
            learning_insights = fallback_insights

        try:
            from core.revops_intel import revops_intel
            dead_angles = revops_intel.get_retired_angles(min_sends=50, campaign_id=campaign_id)
            if dead_angles:
                pruned_list = list(learning_insights.get("pruned_patterns") or [])
                pruned_list.append(
                    f"Auto-retired zero-reply Touch 1 angles after >=50 sends: {', '.join(dead_angles[:5])}"
                )
                learning_insights["pruned_patterns"] = pruned_list[:4]
        except Exception:
            pass

        # 5. Save evolving patterns into second_brain_memory scoped by campaign_mode + campaign_id
        conn = get_connection()
        try:
            cursor = conn.cursor()
            for hook in learning_insights.get("winning_hooks", []):
                if self._is_clean_memory(hook, mode=eff_mode):
                    cursor.execute("""
                    INSERT INTO second_brain_memory (category, content, performance_score, campaign_id, campaign_mode)
                    VALUES ('winning_hook', ?, 1.5, ?, ?)
                    """, (hook, campaign_id, eff_mode))

            for dead in learning_insights.get("pruned_patterns", []):
                if self._is_clean_memory(dead, mode=eff_mode):
                    cursor.execute("""
                    INSERT INTO second_brain_memory (category, content, performance_score, campaign_id, campaign_mode)
                    VALUES ('pruned_pattern', ?, 0.0, ?, ?)
                    """, (dead, campaign_id, eff_mode))

            directives = learning_insights.get("copy_directives", "")
            if directives and self._is_clean_memory(str(directives), mode=eff_mode):
                cursor.execute("""
                INSERT INTO second_brain_memory (category, content, performance_score, campaign_id, campaign_mode)
                VALUES ('core_directive', ?, 1.2, ?, ?)
                """, (str(directives), campaign_id, eff_mode))

            obj = learning_insights.get("top_objection_handled", {})
            if obj and isinstance(obj, dict) and self._is_clean_memory(obj.get("rebuttal", ""), mode=eff_mode):
                cursor.execute("""
                INSERT INTO second_brain_memory (category, content, sample_quote, campaign_id, campaign_mode)
                VALUES ('objection_handled', ?, ?, ?, ?)
                """, (obj.get("rebuttal", ""), obj.get("objection", ""), campaign_id, eff_mode))

            # Save summary into feedback_insights (preserve actual campaign_id instead of hardcoding 7)
            cursor.execute("""
            INSERT INTO feedback_insights (campaign_id, total_leads, contacted_count, replies_count, won_count, winning_patterns, learnings_summary)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                campaign_id,
                metrics["total_sent"],
                metrics["total_sent"],
                metrics["total_replies"],
                metrics["bookings"],
                json.dumps(learning_insights.get("winning_hooks", [])),
                json.dumps(learning_insights)
            ))

            conn.commit()
        finally:
            conn.close()
        set_system_state(f"brain_eval_sent_{campaign_id or 'all'}", str(total_sent_now))
        set_system_state(f"brain_eval_rep_{campaign_id or 'all'}", str(total_rep_now))

        print(f"[SecondBrain] 🧠 Self-improvement cycle complete. Updated memory with {len(learning_insights.get('winning_hooks', []))} winning hooks.")
        return {
            "metrics": metrics,
            "insights": learning_insights,
            "timestamp": datetime.now().isoformat()
        }

    BANNED_MEMORY_TOKENS = (
        "riverside", "maple st", "main st", "you posted", "posted last week",
        "instagram post", "flood cleanup you posted", "downtown water",
        "aurora award", "recent local award", "certification or award", "regulation change",
        "intake log", "dispatch ticket", "photo text-back", "photo text-backs",
        "capture flow", "backend logistics", "would that be worth hearing more",
        "walking out the door", "no strings attached", "pain right now", "$4,000-$8,000",
        "i hear you", "tiny friction", "friction point", "solid approach", "smooth out",
        "live person answering", "saw your ", "streamline", "current workflow",
        "recent flood", "recent, publicly", "flood response", "flood or fire",
        "storm activity", "last week", "recent storm", "downtown", "river road",
        "how they currently capture", "how do you capture",
        "after hours while a crew is already on site",
        "when a crew is already on site", "when a tech is already on a job",
        "promising a demo/video", "offering a “quick two‑line explanation”",
        "two-line explanation", "any phrasing that pushes a meeting, calendar link, video",
        "specific, observation-based question", "specific, situational question",
        "software builder", "small software", "developer", "early test spots", "small tool",
        "$497", "$99/month", "$99/mo", "instant chat", "sms widget", "chat/sms widget", "chat or sms widget",
    )

    @classmethod
    def _is_clean_memory(cls, txt: str, mode: str = "missed_call_restoration") -> bool:
        low = (txt or "").lower()
        if not low.strip():
            return False
        if mode != "missed_call_restoration":
            general_banned = {
                "riverside", "maple st", "main st", "you posted", "posted last week",
                "instagram post", "flood cleanup you posted", "downtown water",
                "aurora award", "recent local award", "certification or award", "regulation change",
                "intake log", "dispatch ticket", "photo text-back", "photo text-backs",
                "would that be worth hearing more", "walking out the door", "no strings attached",
                "pain right now", "$4,000-$8,000", "i hear you", "tiny friction", "friction point",
                "solid approach", "smooth out", "saw your ", "recent flood", "recent, publicly",
                "flood response", "flood or fire", "storm activity", "last week", "recent storm",
                "downtown", "river road", "how they currently capture", "how do you capture",
                "after hours while a crew is already on site",
                "when a crew is already on site", "when a tech is already on a job",
                "promising a demo/video", "offering a “quick two‑line explanation”",
                "two-line explanation", "any phrasing that pushes a meeting, calendar link, video",
                "$497", "$99/month", "$99/mo",
            }
            return not any(tok in low for tok in general_banned)
        return not any(tok in low for tok in cls.BANNED_MEMORY_TOKENS)

    def get_second_brain_heuristics(
        self,
        for_replies: bool = False,
        campaign_id: Optional[int] = None,
        mode: Optional[str] = None,
    ) -> str:
        """Returns active clean winning rules, pruned anti-patterns, directives, and objection handlers scoped cleanly to campaign/mode."""
        eff_mode = mode
        if not eff_mode and campaign_id is not None:
            try:
                from core.campaign_profile import resolve_campaign_profile
                eff_mode = resolve_campaign_profile(campaign_id=campaign_id)["mode"]
            except Exception:
                eff_mode = "missed_call_restoration"
        eff_mode = eff_mode or "missed_call_restoration"

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cols = {r[1] for r in cursor.execute("PRAGMA table_info(second_brain_memory)").fetchall()}
            has_scope = "campaign_mode" in cols and "campaign_id" in cols

            scope_sql = ""
            scope_params: List[Any] = []
            if has_scope and (campaign_id is not None or mode):
                if campaign_id is not None:
                    scope_sql = "AND (campaign_id = ? OR (campaign_id IS NULL AND COALESCE(campaign_mode, 'missed_call_restoration') = ?))"
                    scope_params = [campaign_id, eff_mode]
                else:
                    scope_sql = "AND COALESCE(campaign_mode, 'missed_call_restoration') = ?"
                    scope_params = [eff_mode]

            def _is_valid_for_mode(txt: str) -> bool:
                if not self._is_clean_memory(txt, mode=eff_mode):
                    return False
                if eff_mode != "missed_call_restoration":
                    low = (txt or "").lower()
                    if any(k in low for k in ("water damage", "homeowner", "damage photo", "restoration crew", "$497", "$99")):
                        return False
                return True

            if for_replies:
                cursor.execute(f"""
                SELECT sample_quote, content FROM second_brain_memory
                WHERE category = 'objection_handled' {scope_sql}
                ORDER BY id DESC LIMIT 5
                """, scope_params)
                objs = [
                    f"Objection '{r['sample_quote']}': counter with '{r['content']}'"
                    for r in cursor.fetchall()
                    if r["sample_quote"] and _is_valid_for_mode(r["content"])
                ][:3]
                return ("VALIDATED OBJECTION COUNTERS: " + " | ".join(objs)) if objs else ""

            cursor.execute(f"""
            SELECT content FROM second_brain_memory
            WHERE category = 'winning_hook' {scope_sql}
            ORDER BY id DESC LIMIT 8
            """, scope_params)
            hooks = [r["content"] for r in cursor.fetchall() if _is_valid_for_mode(r["content"])][:3]

            cursor.execute(f"""
            SELECT content FROM second_brain_memory
            WHERE category = 'pruned_pattern' {scope_sql}
            ORDER BY id DESC LIMIT 8
            """, scope_params)
            pruned = [r["content"] for r in cursor.fetchall() if _is_valid_for_mode(r["content"])][:3]

            cursor.execute(f"""
            SELECT content FROM second_brain_memory
            WHERE category = 'core_directive' {scope_sql}
            ORDER BY id DESC LIMIT 5
            """, scope_params)
            clean_dirs = [r["content"] for r in cursor.fetchall() if _is_valid_for_mode(r["content"])]
            dir_row = {"content": clean_dirs[0]} if clean_dirs else None

            cursor.execute(f"""
            SELECT sample_quote, content FROM second_brain_memory
            WHERE category = 'objection_handled' {scope_sql}
            ORDER BY id DESC LIMIT 5
            """, scope_params)
            objs = [
                f"Objection '{r['sample_quote']}': counter with '{r['content']}'"
                for r in cursor.fetchall()
                if r["sample_quote"] and _is_valid_for_mode(r["content"])
            ][:2]
        finally:
            conn.close()

        heuristics = []
        if hooks:
            heuristics.append("WINNING ANGLES (DO MORE OF THIS): " + " | ".join(hooks))
        if pruned:
            heuristics.append("PRUNED PATTERNS (DO NOT USE THIS): " + " | ".join(pruned))
        if dir_row and dir_row["content"]:
            heuristics.append("ADAPTIVE DIRECTIVE: " + str(dir_row["content"]))
        if objs:
            heuristics.append("OBJECTION COUNTERS: " + " | ".join(objs))

        return "\n".join(heuristics)

second_brain = SecondBrainOS()

async def optimize_campaign_learning(campaign_id: int):
    """Backward compatibility alias for second_brain.evolve_second_brain."""
    return await second_brain.evolve_second_brain(campaign_id)

