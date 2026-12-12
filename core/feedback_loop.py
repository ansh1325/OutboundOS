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

            # 2. Total replies & positive replies (includes 'won' so converted deals never drop out of metrics)
            cursor.execute(f"""
            SELECT COUNT(l.id) as total_replies,
                   SUM(CASE WHEN lower(l.status) IN ('replied', 'interested', 'meeting_booked', 'call_booked', 'hot_deal_in_progress', 'won') THEN 1 ELSE 0 END) as positive_replies,
                   SUM(CASE WHEN lower(l.status) IN ('meeting_booked', 'call_booked', 'won') THEN 1 ELSE 0 END) as bookings
            FROM leads l
            WHERE l.status IN ('replied', 'interested', 'meeting_booked', 'call_booked', 'hot_deal_in_progress', 'won', 'not_interested') {camp_filter.replace('AND l.campaign_id', 'AND campaign_id')}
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

        # 4. Fetch active campaign details
        camp_info = {}
        if campaign_id:
            cursor.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,))
            c_row = cursor.fetchone()
            if c_row:
                camp_info = dict(c_row)

        prompt = f"""
You are the adaptive Second Brain OS for an autonomous B2B outbound engine.
NOTHING in copy or positioning is fixed—only double down on angles, subject styles, and closing resources that earn real replies and bookings, and prune anything ignored or pushy.

CRITICAL OUTBOUND PHILOSOPHY:
- Cold emails (Touch 1-5 BEFORE a prospect replies) must NEVER push calendar links, attach files, claim unverified results, or clone the same repetitive survey sentence across inboxes. Their job is rotating fresh, specific, plain-spoken founder hooks that give a busy owner an effortless, zero-pressure reason to reply.
- Once a prospect replies/engages, answer clearly in plain text (never quote pricing on the first ask; only share flexible $497+$99/mo if they insist a second time) and proactively use created resources (25s demo video, custom branded intake mockup, live website intake check, or partner brief) ONLY when it removes friction and moves them toward a 15-min meeting.
- Never invent unverified statistics, benchmarks, fake street names (e.g. 'Riverside St.', 'Maple St.'), fake social media posts ('saw your post'), or numerical claims (do NOT fabricate "2-3 leads/week", percentages, or dollar estimates) in winning_hooks, rebuttals, or copy_directives.
- Never save meta-bans on harmless preview/example questions ("two-line look", "quick preview", "custom example") that contradict Touch 1/2 CTAs.

TELEMETRY & EMPIRICAL PERFORMANCE:
- Metrics: {json.dumps(metrics)}
- Per-Step Reply Breakdown: {json.dumps(step_performance)}
- Reply Closing Action Breakdown: {json.dumps(action_performance)}
- WINNING SENT EMAILS (Got Real Replies): {json.dumps(winning_samples[:5])}
- ACTUAL PROSPECT REPLY QUOTES: {json.dumps(real_reply_quotes[:5])}
- IGNORED / NO-REPLY / UNSUBSCRIBED EMAILS: {json.dumps(ignored_samples[:5])}
- Focus: {camp_info.get('icp_description', 'Independent US Water Damage Restoration Contractors')}

TASK (SELF-IMPROVEMENT SYNTHESIS):
1. Identify 2 "winning_hooks": specific angles, subjects, or peer questions empirically earning replies (or if 0 replies yet, craft 2 distinct exploratory hypotheses testing new operational angles instead of repeating ignored wording). Zero fabricated stats.
2. Identify 2 "pruned_patterns": specific phrasing, hype, repetitive wording, or call-pushing habits from IGNORED samples to stop using immediately.
3. Synthesize "top_objection_handled": real prospect hesitation or likely friction + a calm, non-pushy plain-text peer response (zero invented stats, zero uninvited calendar links, never mention video unless answering a request).
4. Formulate "copy_directives": concrete instruction changing how the next batch of cold Touch 1 and Touch 2-5 follow-ups should be written (zero cold video offers, zero cold calendar links, zero fabricated stats).

Return a valid JSON object with EXACT keys:
- "winning_hooks": list of 2 strings
- "pruned_patterns": list of 2 strings
- "top_objection_handled": {{"objection": string, "rebuttal": string}}
- "copy_directives": string
"""

        system_prompt = "You are an empirical B2B outbound optimizer. Keep only what earns human replies, prune what gets ignored, never fabricate statistics or mention video, and never recommend pushy sales tactics. Return valid JSON."

        try:
            learning_insights = await llm.generate_json(prompt, system_prompt)
            if not isinstance(learning_insights, dict) or "winning_hooks" not in learning_insights:
                raise ValueError("Sparse learning response")
        except Exception:
            learning_insights = {
                "winning_hooks": [
                    "Ask a concrete operational question about after-hours overflow routing without pitching calls",
                    "Keep follow-ups short and varied—highlight caller drop-off during job-site hours rather than repeating Touch 1"
                ],
                "pruned_patterns": [
                    "Do not stuff Calendly links or call requests into cold follow-ups before a prospect replies",
                    "Stop repeating identical 'Saw your crew handles...' wording across every batch if reply rate is flat"
                ],
                "top_objection_handled": {
                    "objection": "We already use an answering service or forward to an on-call phone",
                    "rebuttal": "Answering services often leave stressed homeowners on hold; immediate SMS capture grabs their address and damage details right away so your on-call tech calls back with full context."
                },
                "copy_directives": "Rotate fresh operational hooks across new leads, vary subject styles instead of identical prefixes, and never ask for a call on unread cold sequences."
            }

        # 5. Save evolving patterns into second_brain_memory table using unified BANNED_MEMORY_TOKENS filter
        for hook in learning_insights.get("winning_hooks", []):
            if self._is_clean_memory(hook):
                cursor.execute("""
                INSERT INTO second_brain_memory (category, content, performance_score)
                VALUES ('winning_hook', ?, 1.5)
                """, (hook,))

        for dead in learning_insights.get("pruned_patterns", []):
            if self._is_clean_memory(dead):
                cursor.execute("""
                INSERT INTO second_brain_memory (category, content, performance_score)
                VALUES ('pruned_pattern', ?, 0.0)
                """, (dead,))

        directives = learning_insights.get("copy_directives", "")
        if directives and self._is_clean_memory(str(directives)):
            cursor.execute("""
            INSERT INTO second_brain_memory (category, content, performance_score)
            VALUES ('core_directive', ?, 1.2)
            """, (str(directives),))

        obj = learning_insights.get("top_objection_handled", {})
        if obj and isinstance(obj, dict) and self._is_clean_memory(obj.get("rebuttal", "")):
            cursor.execute("""
            INSERT INTO second_brain_memory (category, content, sample_quote)
            VALUES ('objection_handled', ?, ?)
            """, (obj.get("rebuttal", ""), obj.get("objection", "")))

        # 5. Save summary into feedback_insights
        cursor.execute("""
        INSERT INTO feedback_insights (campaign_id, total_leads, contacted_count, replies_count, won_count, winning_patterns, learnings_summary)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            campaign_id or 7,
            metrics["total_sent"],
            metrics["total_sent"],
            metrics["total_replies"],
            metrics["bookings"],
            json.dumps(learning_insights.get("winning_hooks", [])),
            json.dumps(learning_insights)
        ))

        conn.commit()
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
    )

    @classmethod
    def _is_clean_memory(cls, txt: str) -> bool:
        low = (txt or "").lower()
        return bool(low.strip()) and not any(tok in low for tok in cls.BANNED_MEMORY_TOKENS)

    def get_second_brain_heuristics(self, for_replies: bool = False) -> str:
        """Returns active clean winning rules, pruned anti-patterns, directives, and objection handlers."""
        conn = get_connection()
        cursor = conn.cursor()
        if for_replies:
            cursor.execute("""
            SELECT sample_quote, content FROM second_brain_memory
            WHERE category = 'objection_handled'
            ORDER BY id DESC LIMIT 5
            """)
            objs = [
                f"Objection '{r['sample_quote']}': counter with '{r['content']}'"
                for r in cursor.fetchall()
                if r["sample_quote"] and self._is_clean_memory(r["content"])
            ][:3]
            conn.close()
            return ("VALIDATED OBJECTION COUNTERS: " + " | ".join(objs)) if objs else ""
        cursor.execute("""
        SELECT content FROM second_brain_memory
        WHERE category = 'winning_hook'
        ORDER BY id DESC LIMIT 8
        """)
        hooks = [r["content"] for r in cursor.fetchall() if self._is_clean_memory(r["content"])][:3]

        cursor.execute("""
        SELECT content FROM second_brain_memory
        WHERE category = 'pruned_pattern'
        ORDER BY id DESC LIMIT 8
        """)
        pruned = [r["content"] for r in cursor.fetchall() if self._is_clean_memory(r["content"])][:3]

        cursor.execute("""
        SELECT content FROM second_brain_memory
        WHERE category = 'core_directive'
        ORDER BY id DESC LIMIT 5
        """)
        clean_dirs = [r["content"] for r in cursor.fetchall() if self._is_clean_memory(r["content"])]
        dir_row = {"content": clean_dirs[0]} if clean_dirs else None

        cursor.execute("""
        SELECT sample_quote, content FROM second_brain_memory
        WHERE category = 'objection_handled'
        ORDER BY id DESC LIMIT 5
        """)
        objs = [
            f"Objection '{r['sample_quote']}': counter with '{r['content']}'"
            for r in cursor.fetchall()
            if r["sample_quote"] and self._is_clean_memory(r["content"])
        ][:2]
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

